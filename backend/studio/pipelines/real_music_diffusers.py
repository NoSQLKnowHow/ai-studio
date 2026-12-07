"""The real Stable Audio 3.0 and ACE-Step 1.5 pipelines (DESIGN.md §51), the two music models that are a single `diffusers` pipeline each (released in diffusers 0.40.0, the version the
music worker already has). They run in the music worker only, one model in memory at a time, like MiniMax-Music3 (`real_music.py`).

What the two pipelines do (read from the diffusers 0.40.0 source, not guessed):
  * both are **diffusion** models: the length of the track is fixed before it is made (`duration=` for Stable Audio, `audio_duration=` for ACE-Step), so the length asked for is the length made,
    unlike MiniMax-Music3's language model, which may decide the piece is over;
  * both return `.audios` as a tensor `(batch, channels, samples)` of floats, stereo, at `pipe.vae.config.sampling_rate` (Stable Audio) or `pipe.sample_rate` (ACE-Step, 48 kHz);
  * both call `callback_on_step_end(pipe, step, timestep, kwargs)` after every step and take a dict back (an empty one changes nothing): that is where progress is reported and Cancel
    is checked (`Canceled` is not an `Exception`, so it passes through the pipeline's own handlers).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from .. import musicmodels as music_models
from .base import Canceled, MusicJob, MusicProgress, MusicResult, PipelineError, PipelineLoadError, PipelineUnavailable
from .hub import load_with_hub_mode
from .real import describe_error, device_info, require_gpu, translate_load_error
from .real_music import MUSIC_REBUILD_HINT, translate_music_error
from ..wavfile import pcm16_from_array

log = logging.getLogger("studio.pipelines.real_music_diffusers")
SUPPORTS = {"music": True, "instrumental": True, "step_progress": True, "cancel": True}


def import_runtime(class_name: str, label: str) -> tuple[Any, Any]:
    """Import torch and the model's pipeline class from diffusers, turning every failure into PipelineUnavailable (with what to do)."""
    try:
        import torch
    except ImportError as exc:
        raise PipelineUnavailable("PyTorch is not installed in this environment.",
                                  hint="Run the studio from its container image, which is built on NVIDIA's PyTorch image for the Spark.") from exc
    try:
        import diffusers
    except ImportError as exc:
        raise PipelineUnavailable("The diffusers package is not installed.", hint=MUSIC_REBUILD_HINT) from exc
    except Exception as exc:
        raise PipelineUnavailable(f"Importing diffusers failed: {describe_error(exc)}",
                                  hint="Usually a version clash between torch, transformers and diffusers. " + MUSIC_REBUILD_HINT) from exc
    try:
        pipeline_cls = getattr(diffusers, class_name)
    except Exception as exc:  # an older diffusers has no such pipeline
        raise PipelineUnavailable(f"diffusers {getattr(diffusers, '__version__', '?')} does not provide the {label} pipeline ({class_name}): {describe_error(exc)}",
                                  hint="The music worker needs diffusers 0.40.0 or newer, which the image puts in its own folder (STUDIO_MUSIC_LIBS). " + MUSIC_REBUILD_HINT) from exc
    if type(pipeline_cls).__name__ == "DummyObject" or ".dummy_" in getattr(pipeline_cls, "__module__", ""):
        raise PipelineUnavailable(f"diffusers is installed, but the {label} pipeline is only a placeholder: its PyTorch or transformers side failed to import.",
                                  hint="`python -c 'import transformers'` in the container shows why. " + MUSIC_REBUILD_HINT)
    return torch, pipeline_cls


# diffusers' own rotary-position classes that build their positions from `inv_freq.dtype`: Stable Audio 3's transformer (`StableAudio3RotaryEmbedding`) and, inside its audio decoder
# (`AutoencoderSAME`), `RotaryEmbedding`. Both are made as `Class(dim, base=10000)`.
ROTARY_CLASSES = ("StableAudio3RotaryEmbedding", "RotaryEmbedding")
ROTARY_TOLERANCE = 1e-2  # how far (relative) a half-precision table may be from the recomputed one and still be "the same table": rounding is under 0.4%, another base is far off


def keep_rotary_in_float32(pipe: Any, torch: Any) -> int:
    """Put every rotary frequency table of the pipeline's models back in float32, and return how many it changed (DESIGN.md §51.13).

    Why: a rotary position embedding rotates by `position x frequency`. diffusers' Stable Audio 3 code makes the positions with `torch.arange(length, dtype=inv_freq.dtype)`, and `inv_freq` is a
    buffer, so loading the model as float16 (what its pipeline example does) makes the positions float16 too. Half precision holds whole numbers exactly only up to 2048 and in steps of 2 above it,
    so past position 2048 neighbouring frames get the SAME angle, and the angles of the fast channels are off by a large part of a radian long before. The transformer then cannot tell where
    in the track it is, and, worse, the audio decoder (which has its own table and attends to its neighbours by relative position) cannot join frames: the sound turns to digital noise, from
    the time the track passes about 2048 frames (about three minutes for this model). The tables are tiny, so they cost nothing to keep in float32, which is what the reference does.

    Only diffusers' own classes of this kind are touched (others, such as the text encoder's, already compute in float32), each is recomputed by its own constructor (so by its own formula), and
    one whose old table is not the same table to within rounding (another base) is left alone and said so."""
    changed = 0
    for component in (getattr(pipe, "components", None) or {}).values():
        walk = getattr(component, "modules", None)
        if not callable(walk):
            continue
        for module in walk():
            kind = type(module)
            old = getattr(module, "inv_freq", None)
            if kind.__name__ not in ROTARY_CLASSES or not kind.__module__.startswith("diffusers") or old is None or old.dtype == torch.float32:
                continue
            fresh = kind(old.shape[0] * 2).inv_freq  # (made in float32 by the class's own formula)
            was, now = old.tolist(), fresh.tolist()
            if len(was) != len(now) or any(abs(a - b) > ROTARY_TOLERANCE * abs(b) for a, b in zip(was, now)):
                log.warning("not changing the rotary table of %s: it is not the default one (base 10000)", kind.__name__)
                continue
            module.inv_freq = fresh.to(device=old.device)
            changed += 1
    return changed


class DiffusersMusicPipeline:
    """What the two have in common: load through the hub-mode rules, generate one track with progress and Cancel, turn the answer into 16-bit PCM. A subclass says which diffusers class
    it is, how its call is made (`call`) and the rate of its audio (`rate_of`)."""

    name = "real"
    class_name = ""  # the diffusers class
    label = ""  # the model's name, for messages
    gated = False  # the files need a Hugging Face login and acceptance of the model's terms
    default_dtype = "bfloat16"  # the precision of the example on the model's own card
    music_id = ""  # the model's id in `musicmodels` (which knows whether it needs converting, and with what)
    dtype_env = ""  # the environment variable that can name another precision for this model (the server sets it from its settings, `worker_env`); empty = none

    def __init__(self, model: str, hub_mode: str = "auto", device: str = "cuda", dtype: str = ""):
        self.model = model
        self.hub_mode = hub_mode
        self.device = device  # "cuda" for real; a test with a tiny model may use "cpu" (float32)
        self.dtype = dtype or (os.environ.get(self.dtype_env, "").strip().lower() if self.dtype_env else "") or self.default_dtype
        self._pipe: Any = None
        self._torch: Any = None

    # ------------------------------------------------------------------ what a subclass says
    def call(self, pipe: Any, job: MusicJob, generator: Any, on_step: Any) -> Any:
        raise NotImplementedError

    def rate_of(self, pipe: Any) -> int:
        raise NotImplementedError

    # ------------------------------------------------------------------ the pipeline's interface
    @classmethod
    def probe(cls) -> dict[str, Any]:
        """GPU-free check at server start: can the pipeline's class be imported, and is a GPU visible?"""
        torch, _ = import_runtime(cls.class_name, cls.label)
        require_gpu(torch)
        import diffusers

        return {"pipeline": "real", "supports": dict(SUPPORTS), "device": device_info(torch), "diffusers": getattr(diffusers, "__version__", "?")}

    def download_plan(self) -> Any:
        from .progress import plan_for

        return plan_for(self.model, self.hub_mode)

    def check_layout(self) -> None:
        """Before anything is loaded: can what is set be loaded by diffusers at all? Its `from_pretrained` reads `model_index.json` first, and where there is none the answer is a bare
        "404 Entry Not Found" (what a person got from `stabilityai/stable-audio-3-medium`, which Stability publishes in its own format, DESIGN.md §51.12). So ask, and say it in words.

        A local folder is looked at; a Hub id is asked about (one small question) unless the files may not be fetched (offline mode). Anything that stops the question (no network, a gated
        repository this token cannot open, the Hub down) is not this check's to report: the load itself says what went wrong, as it always did."""
        if music_models.is_folder(self.model):
            if not (Path(self.model).expanduser() / "model_index.json").is_file():
                raise self.not_diffusers()
            return
        if self.hub_mode == "offline":
            return
        try:
            from huggingface_hub import file_exists

            present = file_exists(self.model, "model_index.json")
        except Exception:  # noqa: BLE001 - see above
            return
        if not present:
            raise self.not_diffusers()

    def not_diffusers(self) -> PipelineLoadError:
        """The words for a model location that has no `model_index.json`: for a model that is converted, what to run; for another, what is wrong with the location."""
        model = music_models.BY_ID.get(self.music_id)
        if model is not None and model.converted_by:
            reason, hint = music_models.convert_words(model)
            if not music_models.is_folder(self.model):  # a Hub id was set (an old .env line, or a copy of the example): say so, and what to put instead
                reason = f"{self.label}'s repository ({self.model}) is not in diffusers' format: it has no model_index.json, so it cannot be loaded by name. {reason}"
                hint += f" Then set STUDIO_MUSIC_MODEL_STABLE_AUDIO={music_models.CONVERTED_STABLE_AUDIO} in .env, or delete that line (it is the default), and run `docker compose up -d`."
            return PipelineLoadError(reason, hint=hint)
        return PipelineLoadError(f"{self.label}'s files at {self.model} are not a diffusers model: there is no model_index.json.",
                                 hint="Point the setting at a Hugging Face id of a diffusers repository, or at a folder that has model_index.json in it.")

    def load(self) -> dict[str, Any]:
        torch, pipeline_cls = import_runtime(self.class_name, self.label)
        if self.device == "cuda":
            require_gpu(torch)
        self.check_layout()
        log.info("loading %s (%s, files: %s)", self.model, self.dtype, self.hub_mode)

        def fetch(offline: bool) -> Any:
            extra: dict[str, Any] = {"local_files_only": True} if offline else {}
            return pipeline_cls.from_pretrained(self.model, torch_dtype=getattr(torch, self.dtype), **extra)

        try:
            pipe = load_with_hub_mode(fetch, self.hub_mode, self.model)
            pipe.to(self.device)
            fixed = keep_rotary_in_float32(pipe, torch)  # (whatever the precision of the weights: DESIGN.md §51.13)
            if fixed:
                log.info("%s: %d rotary table(s) kept in float32", self.label, fixed)
        except Exception as exc:
            raise self.translate_load(exc, torch) from exc
        configure = getattr(pipe, "set_progress_bar_config", None)
        if callable(configure):
            configure(disable=True)  # progress is reported through the protocol instead
        self._pipe, self._torch = pipe, torch
        return {"pipeline": self.name, "supports": dict(SUPPORTS), "device": device_info(torch)}

    def translate_load(self, exc: Exception, torch: Any) -> PipelineError:
        """A load failure in words. A gated repository (Stable Audio) is told apart, because the fix is the person's: accept the terms and give the studio a token."""
        text = f"{type(exc).__name__} {exc}".lower()
        if "model_index.json" in text and ("404" in text or "entry not found" in text or "entrynotfound" in text):
            return self.not_diffusers()
        if "gated" in text or "401" in text or "403" in text or "restricted" in text:
            return PipelineLoadError(f"{self.label}'s files are gated: Hugging Face has not given this server access to them.",
                                     hint=f"Sign in to Hugging Face, open the model's page ({self.model}) and accept its terms, then put your token in .env as HF_TOKEN and run `docker compose up -d`.")
        return translate_load_error(exc, torch, self.hub_mode == "offline")

    def generate(self, job: MusicJob, index: int, seed: int, on_progress: MusicProgress) -> MusicResult:
        if self._pipe is None:
            raise PipelineError("The music model is not loaded.")
        pipe, torch = self._pipe, self._torch
        total = max(1, int(job.steps))

        def on_step(_pipe: Any, step: int, _timestep: Any, _kwargs: Any) -> dict:
            on_progress("render", min(step + 1, total), total)  # (raises Canceled when the person pressed Cancel)
            return {}

        try:
            result = self.call(pipe, job, torch.Generator(self.device).manual_seed(seed), on_step)
        except Canceled:
            raise
        except Exception as exc:
            raise translate_music_error(exc, torch) from exc
        on_progress("finish", 0, 1)
        audio = result.audios[0]  # (channels, samples), floats in [-1, 1]
        rate = self.rate_of(pipe)
        return MusicResult(pcm=pcm16_from_array(audio), sample_rate=rate, channels=int(audio.shape[0]), seconds=audio.shape[-1] / rate)


class RealStableAudioMusic(DiffusersMusicPipeline):
    """Stable Audio 3.0 (Medium): instrumental music and sounds from a plain description, `duration` seconds exactly, 8 distilled steps. No lyrics."""

    class_name = "StableAudio3Pipeline"
    music_id = music_models.STABLE_AUDIO
    dtype_env = "STUDIO_MUSIC_STABLE_AUDIO_DTYPE"
    label = "Stable Audio 3.0"
    gated = True
    default_dtype = "float16"  # as the example in its diffusers pipeline and on its card: `torch_dtype=torch.float16`

    def call(self, pipe: Any, job: MusicJob, generator: Any, on_step: Any) -> Any:
        return pipe(job.prompt, duration=float(job.duration), num_inference_steps=job.steps, generator=generator, callback_on_step_end=on_step, output_type="np")

    def rate_of(self, pipe: Any) -> int:
        return int(pipe.vae.config.sampling_rate)


class RealAceStepMusic(DiffusersMusicPipeline):
    """ACE-Step 1.5: a song model that is instrumental when its lyrics are the tag `[Instrumental]` (or empty: `job.lyrics` says which, the server's setting decides), `audio_duration`
    seconds exactly, up to ten minutes, 48 kHz stereo."""

    class_name = "AceStepPipeline"
    music_id = music_models.ACE_STEP
    label = "ACE-Step 1.5"

    def call(self, pipe: Any, job: MusicJob, generator: Any, on_step: Any) -> Any:
        lyrics = job.lyrics
        if lyrics.strip().lower() == "[instrumental]" and os.environ.get("STUDIO_MUSIC_ACE_INSTRUMENTAL", "tag") == "empty":
            lyrics = ""  # the other way of saying "no singing" (STUDIO_MUSIC_ACE_INSTRUMENTAL, DESIGN.md §51.4)
        return pipe(prompt=job.prompt, lyrics=lyrics, audio_duration=float(job.duration), num_inference_steps=job.steps, generator=generator,
                    callback_on_step_end=on_step, output_type="np")

    def rate_of(self, pipe: Any) -> int:
        return int(pipe.sample_rate)
