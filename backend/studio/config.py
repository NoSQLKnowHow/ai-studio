"""Server configuration, read from environment variables (DESIGN.md §13).

Every problem is collected and reported at once, so a misconfigured container
fails at start-up with one readable message instead of failing later.
"""

from __future__ import annotations

import os
import shlex
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlsplit

from . import imagemodels as image_models
from . import musicmodels as music_models

PIPELINES = ("real", "fake")
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}
UPSCALER_DEVICES = ("auto", "cuda", "cpu")  # STUDIO_UPSCALER_DEVICE (DESIGN.md §28.3)
HUB_MODES = ("auto", "offline", "online")  # STUDIO_LOCAL_FILES_ONLY: auto (cache first), true/offline, false/online (§26.11)
OLLAMA_THINK_MODES = ("on", "off", "model")  # STUDIO_OLLAMA_THINK (DESIGN.md §37.4): send think:true, think:false, or nothing
VIDEO_QUANTIZATIONS = ("none", "fp8-cast", "nvfp4-prequant")  # STUDIO_VIDEO_QUANTIZATION: the values of the LTX program's own --quantization (DESIGN.md §46.12)
VIDEO_OFFLOADS = ("none", "cpu")  # STUDIO_VIDEO_OFFLOAD: the program's --offload cpu, or nothing
LOCAL_EDIT_HINT = ("Change only what is inside the red outline. Everything outside the outline must stay exactly as it is, and the red outline itself must not appear in the result.")  # §48.3
BUILDER_LLMS = ("real", "fake")  # STUDIO_BUILDER_LLM: the real Ollama, or the scripted model the page's tests use
_KEEP_ALIVE = re.compile(r"^-?[0-9]+(s|m|h)?$")  # what Ollama's keep_alive takes that the studio allows: seconds, or a number with s, m or h


class ConfigError(Exception):
    """The environment configuration is invalid. The message lists every problem."""


@dataclass(frozen=True)
class Settings:
    model: str = "Qwen/Qwen-Image-2.1"
    data_dir: Path = Path("/data")
    pipeline: str = "real"
    host: str = "0.0.0.0"
    port: int = 8080
    allowed_hosts: tuple[str, ...] = ()  # empty = accept any Host header
    idle_timeout_min: float = 30.0  # 0 = unload as soon as the queue is empty
    queue_cap: int = 10
    retention_days: int = 30
    bin_days: int = 30  # how long a deleted run stays in the bin (DESIGN.md §30); 0 = no bin: deleting is for good
    max_images_per_run: int = 8
    max_prompt_chars: int = 8000
    max_upload_mb: int = 20
    max_input_images: int = 4  # per edit; Qwen allows up to 10, raised only after measuring on the Spark
    max_master_mb: int = 1500  # the biggest TIFF master that is kept as it is (DESIGN.md §49.4); 100 megapixels at 16 bits is about 600 MB
    max_master_mp: int = 250  # and the most megapixels it may have
    local_edit_hint: str = LOCAL_EDIT_HINT  # the sentence added to the words of a local edit, which tells the model what the red line means (DESIGN.md §48.3); empty = none
    upload_ttl_hours: int = 24  # how long an upload that no run has claimed is kept
    draft_size: int = 512  # a draft's long side in pixels (DESIGN.md §22.2)
    draft_steps: int = 12  # the most steps a draft may use
    edit_warn_units: int = 8  # an edit costing more "units" (images x (resolution/1024)^2) gets a warning; 0 = never (DESIGN.md §21.4)
    min_free_gb: Optional[float] = None  # None = memory pre-flight check off (set after measuring, M2)
    cpu_offload: bool = False
    image_models_dir: Optional[Path] = None  # where the person's own image-model manifests are (DESIGN.md §52.3); None = `image-models` in the data folder
    image_libs: Optional[Path] = None  # the folder holding the diffusers that a manifest's "libs" names, one folder each (§52.7); None = no model has its own
    # "Variations of this picture" (DESIGN.md §43.3): off until a Spark experiment (§43.9) has shown that the editing model makes a recognisable variation of a
    # picture. While it is off the dialog shows the choice greyed with a reason, and the server refuses a run that asks for it.
    variations_from_picture: bool = False
    tag_suggestions: int = 5  # how many tags Suggest asks the Prompt builder's model for; 0 switches Suggest off (DESIGN.md §45.6)
    hub_mode: str = "auto"  # where model files come from (DESIGN.md §26.11): "auto" cache first, "offline" never online, "online" as before
    music_model: str = "MiniMaxAI/MiniMax-Music3"  # MiniMax-Music3's id or folder (kept under this name since 1.8); the other music models have their own settings below
    music_model_stable_audio: str = music_models.CONVERTED_STABLE_AUDIO  # Stable Audio 3.0 (DESIGN.md §51): the folder `scripts/convert_stable_audio_3.py` makes from Stability's gated files (HF_TOKEN), not a Hub id (§51.12)
    music_model_ace_step: str = "ACE-Step/acestep-v15-xl-turbo-diffusers"  # ACE-Step 1.5, the XL turbo checkpoint (8 steps); another checkpoint may be named here
    music_ace_instrumental: str = "tag"  # how ACE-Step is asked for no singing: "tag" sends the lyrics `[Instrumental]`, "empty" sends none (DESIGN.md §51.4: the Spark will say which it follows)
    music_stable_audio_dtype: str = ""  # the precision Stable Audio 3.0 is loaded in: "" = its own default (float16), or float16, bfloat16 or float32 (DESIGN.md §51.13)
    music_default: str = "minimax-music3"  # the model the Music tab starts on and a request that names none uses (`musicmodels.ids()`)
    music_min_free_gb: Optional[float] = None  # like min_free_gb, for the music model (about 24 GB loaded)
    music_max_seconds: int = 300  # the longest `duration` a run may ask for; each model also has its own limit (MiniMax 360, Stable Audio 380, ACE-Step 600: musicmodels.py)
    music_max_tracks: int = 4  # versions per music run
    music_libs: Optional[Path] = None  # a folder put first on the music worker's Python path (the image's own diffusers 0.40.0)
    upscaler_model: Optional[Path] = None  # Enlarge's model file (DESIGN.md §28.3); None = $HF_HOME/upscalers/RealESRGAN_x2plus.pth
    upscaler_device: str = "auto"  # where Enlarge runs: auto (the GPU if there is one), cuda, or cpu
    # The command that cleans up one drawing into an SVG (DESIGN.md §31.12.4): the program and its first arguments, to which the server adds `--source`,
    # `--options` and `--out`. Empty means the engine's own, `python -m studio.vector.job`. It exists so that the server's tests run a fake job and need
    # no engine; STUDIO_VECTOR_JOB_COMMAND is the same thing for a person (split like a shell command line).
    vector_job_command: tuple[str, ...] = ()
    # The Prompt builder (DESIGN.md §37.4). The address of the person's Ollama is read from their own `.env` and from nowhere else; it is kept out of
    # `repr` (so that a settings object that finds its way into a log line does not carry it) and is never put in a message the server sends (§37.3 rule 12).
    ollama_url: str = field(default="", repr=False)  # "" = the Prompt builder is not set up
    ollama_model: str = "qwen4"  # the model that writes the prompts (DESIGN.md §50.6): qwen4 unless STUDIO_OLLAMA_MODEL names another; a name with no tag finds the one tag Ollama has of it. The builder is set up by its ADDRESS (`ollama_url`)
    ollama_vision_model: str = ""  # the model used when a picture is attached; "" = the main model, if it reports it can look at pictures
    ollama_keep_alive: str = "5m"  # sent on every request: how long Ollama keeps its model in memory afterwards ("0" = unload at once)
    ollama_num_ctx: int = 32768  # the context window asked for, in tokens (§37.6 choice 19)
    ollama_think: str = "on"  # on: think:true, off: think:false, model: send nothing (§37.6 choice 14)
    ollama_timeout_s: int = 120  # how long Ollama may stay silent before a reply fails (§37.6 choice 18)
    ollama_max_reply_s: int = 900  # the longest one reply may take altogether
    builder_at_once: int = 1  # replies written at the same time (§37.3 rule 9)
    builder_llm: str = "real"  # "fake" = the scripted model of the tests (§37.4)
    # Speech: text read aloud (DESIGN.md §38.10). Engines are named by their ids, which only the speech registry knows, so a model path is looked up by id.
    speech_engines: tuple[str, ...] = ()  # the engines to offer (STUDIO_SPEECH_ENGINES); empty = every one the registry has
    speech_libs: Optional[Path] = None  # a folder holding one folder of libraries per engine, put first on that engine's worker path (§38.3)
    speech_models: tuple[tuple[str, str], ...] = ()  # (engine id, model id or path) from STUDIO_SPEECH_<ID>_MODEL; an engine not listed uses its own default
    speech_min_free_gb: Optional[float] = None  # the memory check before a speech engine loads; None = the engine's own estimate (real pipeline only)
    speech_gpu_fraction: float = 0.2  # the share of GPU memory an engine that runs a server of its own may let that server take (§38.3)
    speech_max_chars: int = 1_500_000  # the longest text one reading may hold, about 250,000 words
    speech_part_max_chars: int = 30_000  # the longest part of a reading, about 35 minutes of audio
    speech_max_upload_mb: int = 50  # the biggest .txt, .md, .pdf, .epub or .docx file
    speech_fetch_max_mb: int = 5  # the biggest web page
    speech_fetch_timeout_s: int = 20  # the time allowed for each step of fetching a web page (60 seconds in all)
    speech_pause_ms: int = 450  # the pause after a paragraph; a heading's is twice that
    speech_voice_min_seconds: int = 8  # how short and how long a recording of a person's voice may be
    speech_voice_max_seconds: int = 60
    speech_recording_max_mb: int = 30  # the biggest recording of a voice that may be uploaded (a minute of stereo WAV at 48 kHz is under 12 MB)
    speech_ffmpeg: str = "ffmpeg"  # the program that reads a recording that is not a plain WAV (MP3, M4A, OGG, FLAC, WebM); found on the PATH unless a path is given
    speech_decode_timeout_s: int = 30  # how long it may take to read one recording
    speech_temp_hours: int = 24  # how long the candidates of a voice design and an uploaded recording that was not saved are kept; and an audiobook file after it was made or last taken
    speech_audiobook_kbps: int = 64  # the bit rate of the M4B audiobook file (mono AAC), in kilobits a second (DESIGN.md §44.4)
    # Video: clips made by LTX-2.5 (DESIGN.md §46.12, as adjusted by what was measured on the Spark). The real engine runs the LTX program as a child process of the video
    # worker, in an environment of its own (§46.6 option 2): the person's own LTX-2 clone on the host, shared into the container at the same path (`video_ltx_dir`, the first way),
    # or an environment the image built (`video_libs`, the second way); `video_command` and `video_python` say it by hand. The five model files are found under `video_models_dir`.
    # Nothing here downloads anything: the files are the person's own (they were fetched once, by hand, before the studio had a Video tab).
    video_ltx_dir: Optional[Path] = None  # the LTX-2 clone on the host, with its `.venv` and `packages/` (STUDIO_VIDEO_LTX_DIR); the program is `<it>/.venv/bin/python -m ltx_pipelines.distilled`
    video_models_dir: Optional[Path] = None  # the folder that holds diffusion_models/, text_encoders/, vae/, latent_upscale_models/ and model_patches/ (STUDIO_VIDEO_MODELS_DIR)
    # The five files the program needs, each a path relative to `video_models_dir` (or absolute). Empty means "the one file in the usual folder that looks right" (see
    # `studio/video/engines/ltx_files.py`), and an unclear choice is reported by the capability check with the names it found, never guessed.
    video_transformer: str = ""
    video_text_encoder: str = ""
    video_video_vae: str = ""
    video_audio_vae: str = ""
    video_upsampler: str = ""
    video_command: tuple[str, ...] = ()  # the whole command that starts the program, e.g. `/ltx/.venv/bin/python -m ltx_pipelines.distilled`; empty = built from video_python / video_ltx_dir / video_libs
    video_python: Optional[Path] = None  # the interpreter of the program's environment; the command is then `<python> -m ltx_pipelines.distilled`
    video_libs: Optional[Path] = None  # the folder the image builds that environment in (`<libs>/ltx/bin/python`); set by the image, not by a person
    video_extra_args: tuple[str, ...] = ()  # more arguments for the program (for example `--chunked`), put last on its command line
    video_min_free_gb: Optional[float] = None  # the memory check before a clip; None = the engine's own estimate (real pipeline only), 0 = off
    video_min_free_disk_gb: float = 5.0  # the disk space that must stay free after a clip's estimated size (DESIGN.md §46.9)
    video_max_seconds: int = 30  # the longest clip: one pass of the model, as far as the Spark has been seen to make (30 s in 1,036 s)
    video_quantization: str = "none"
    video_offload: str = "none"
    video_timeout_min: int = 0  # the most minutes one clip may take before the program is stopped; 0 = no limit
    video_ffmpeg: str = "ffmpeg"  # makes the poster, the thumbnail and the final file; the program that reads a clip's facts is the next
    video_ffprobe: str = "ffprobe"
    fake_step_delay_ms: int = 30
    static_dir: Optional[Path] = None  # built web UI; None = <repo>/frontend/dist if present

    @property
    def db_path(self) -> Path:
        return self.data_dir / "studio.sqlite"

    @property
    def builder_configured(self) -> bool:
        """Whether the Prompt builder has what it needs to talk to a model: an address and a model name, or the scripted model of the tests."""
        return self.builder_llm == "fake" or bool(self.ollama_url and self.ollama_model)

    @property
    def image_models_folder(self) -> Path:
        """The folder the person's image-model manifests are read from: STUDIO_IMAGE_MODELS_DIR, else `image-models` in the data folder (which is the `./data` folder of the host)."""
        return self.image_models_dir if self.image_models_dir is not None else self.data_dir / "image-models"

    def image_registry(self) -> "image_models.Registry":
        """The image models this server offers (DESIGN.md §52): Qwen-Image-2.1 from STUDIO_MODEL, the studio's own manifests, then the person's. Read once and kept until
        `image_models.forget()` (the Images tab's Look again), so a request does not read the disk; Settings is frozen and has no place of its own for it."""
        return image_models.load_cached(str(self.image_models_folder), self.model, self.min_free_gb)

    def music_repo_for(self, model_id: str = "") -> str:
        """The Hugging Face id (or folder) the music model `model_id` is loaded from; an empty id is the default model (DESIGN.md §51.3)."""
        chosen = music_models.info(model_id or self.music_default).id
        return {music_models.MINIMAX: self.music_model, music_models.STABLE_AUDIO: self.music_model_stable_audio, music_models.ACE_STEP: self.music_model_ace_step}[chosen]

    def speech_model_for(self, engine_id: str) -> str:
        """The model the person chose for a speech engine (STUDIO_SPEECH_<ID>_MODEL), or "" for the engine's own default."""
        return dict(self.speech_models).get(engine_id, "")

    def video_engine_config(self) -> dict[str, object]:
        """What the video worker is told about the environment of the video engine, as plain JSON (`--engine-config`): the worker is a separate process, and it is given these
        explicitly instead of reading them from the environment again, so that a server started with other settings than its environment (a test) is never contradicted."""
        return {
            "models_dir": str(self.video_models_dir) if self.video_models_dir else "", "ltx_dir": str(self.video_ltx_dir) if self.video_ltx_dir else "",
            # where the program's caches go (triton, inductor, Hugging Face, torch): under the data folder, which is the one place the studio's user can always write
            "cache_dir": str(self.data_dir / "video-cache"),
            "files": {"transformer": self.video_transformer, "text_encoder": self.video_text_encoder, "video_vae": self.video_video_vae,
                      "audio_vae": self.video_audio_vae, "upsampler": self.video_upsampler},
            "command": list(self.video_command), "python": str(self.video_python) if self.video_python else "", "libs": str(self.video_libs) if self.video_libs else "",
            "extra_args": list(self.video_extra_args), "quantization": self.video_quantization, "offload": self.video_offload, "timeout_min": self.video_timeout_min,
            "ffmpeg": self.video_ffmpeg, "ffprobe": self.video_ffprobe,
        }

    @property
    def upscaler_model_path(self) -> Path:
        """The upscaler model file Enlarge uses: STUDIO_UPSCALER_MODEL, else RealESRGAN_x2plus.pth in the `upscalers` folder of the
        Hugging Face cache (the folder the container sees as /models, where the probe looks too)."""
        if self.upscaler_model is not None:
            return self.upscaler_model
        return Path(os.environ.get("HF_HOME") or "~/.cache/huggingface").expanduser() / "upscalers" / "RealESRGAN_x2plus.pth"

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        env = os.environ if env is None else env
        errors: list[str] = []

        def text(name: str, default: str) -> str:
            value = env.get(name, default).strip()
            if not value:
                errors.append(f"{name} must not be empty.")
                return default
            return value

        def hint(name: str, default: str) -> str:
            """A sentence of words for the model: empty or unset keeps the default, `off` sends none (an empty value cannot say that: the compose file passes an empty one when the line is not set)."""
            raw = env.get(name, "").strip()
            if len(raw) > 500:
                errors.append(f"{name} is {len(raw)} characters; the most is 500.")
                return default
            return default if raw == "" else "" if raw.lower() == "off" else raw

        def integer(name: str, default: int, lo: int, hi: int) -> int:
            raw = env.get(name)
            if raw is None or raw.strip() == "":
                return default
            try:
                value = int(raw.strip())
            except ValueError:
                errors.append(f"{name}={raw!r} is not a whole number.")
                return default
            if not lo <= value <= hi:
                errors.append(f"{name}={value} is out of range ({lo}-{hi}).")
                return default
            return value

        def boolean(name: str, default: bool) -> bool:
            raw = env.get(name)
            if raw is None or raw.strip() == "":  # like the others: `KEY=` in a .env file means "default"
                return default
            value = raw.strip().lower()
            if value in _TRUE:
                return True
            if value in _FALSE:
                return False
            errors.append(f"{name}={raw!r} is not a boolean (use true/false).")
            return default

        def hub(name: str, default: str) -> str:
            raw = env.get(name)
            if raw is None or raw.strip() == "":
                return default
            value = raw.strip().lower()
            if value == "auto":
                return "auto"
            if value in _TRUE:
                return "offline"
            if value in _FALSE:
                return "online"
            errors.append(f"{name}={raw!r} must be auto, true or false.")
            return default

        def number(name: str, default: float, lo: float, hi: float) -> float:
            raw = env.get(name)
            if raw is None or raw.strip() == "":
                return default
            try:
                value = float(raw.strip())
            except ValueError:
                errors.append(f"{name}={raw!r} is not a number.")
                return default
            if not lo <= value <= hi:
                errors.append(f"{name}={value:g} is out of range ({lo:g}-{hi:g}).")
                return default
            return value

        def optional_float(name: str, lo: float) -> Optional[float]:
            raw = env.get(name)
            if raw is None or raw.strip() == "":
                return None
            try:
                value = float(raw.strip())
            except ValueError:
                errors.append(f"{name}={raw!r} is not a number.")
                return None
            if not value >= lo:
                errors.append(f"{name}={value} must be at least {lo}.")
                return None
            return value

        upscaler_device = env.get("STUDIO_UPSCALER_DEVICE", "auto").strip().lower() or "auto"
        if upscaler_device not in UPSCALER_DEVICES:
            errors.append(f"STUDIO_UPSCALER_DEVICE={upscaler_device!r} must be one of: {', '.join(UPSCALER_DEVICES)}.")
            upscaler_device = "auto"

        try:
            vector_job_command = tuple(shlex.split(env.get("STUDIO_VECTOR_JOB_COMMAND", "")))
        except ValueError as exc:  # an unclosed quote
            errors.append(f"STUDIO_VECTOR_JOB_COMMAND is not a command line ({exc}).")
            vector_job_command = ()

        # The Prompt builder's settings. A bad address is reported WITHOUT echoing it (the address is private: DESIGN.md §37.3 rule 12).
        ollama_url = env.get("STUDIO_OLLAMA_URL", "").strip().rstrip("/")
        if ollama_url:
            try:
                parts = urlsplit(ollama_url)
                shape_ok = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.path == "" and not parts.query and not parts.fragment
                shape_ok = shape_ok and parts.username is None and parts.password is None
                parts.port  # noqa: B018 - raises ValueError for a port that is not a number or out of range
            except ValueError:
                shape_ok = False
            if not shape_ok:
                errors.append("STUDIO_OLLAMA_URL must look like http://host:11434 (a web address with no path, user name or password).")
                ollama_url = ""
        keep_alive = env.get("STUDIO_OLLAMA_KEEP_ALIVE", "").strip().lower() or cls.ollama_keep_alive
        if not _KEEP_ALIVE.match(keep_alive):
            errors.append("STUDIO_OLLAMA_KEEP_ALIVE must be a number of seconds, or a number followed by s, m or h (for example 5m); 0 unloads at once.")
            keep_alive = cls.ollama_keep_alive
        ollama_think = env.get("STUDIO_OLLAMA_THINK", "").strip().lower() or cls.ollama_think
        if ollama_think not in OLLAMA_THINK_MODES:
            errors.append(f"STUDIO_OLLAMA_THINK={ollama_think!r} must be one of: {', '.join(OLLAMA_THINK_MODES)}.")
            ollama_think = cls.ollama_think
        music_ace = env.get("STUDIO_MUSIC_ACE_INSTRUMENTAL", "").strip().lower() or cls.music_ace_instrumental
        if music_ace not in ("tag", "empty"):
            errors.append(f"STUDIO_MUSIC_ACE_INSTRUMENTAL={music_ace!r} must be tag or empty.")
            music_ace = cls.music_ace_instrumental
        music_sa_dtype = env.get("STUDIO_MUSIC_STABLE_AUDIO_DTYPE", "").strip().lower()
        if music_sa_dtype not in ("", "float16", "bfloat16", "float32"):
            errors.append(f"STUDIO_MUSIC_STABLE_AUDIO_DTYPE={music_sa_dtype!r} must be float16, bfloat16 or float32 (or empty).")
            music_sa_dtype = ""
        music_default = env.get("STUDIO_MUSIC_DEFAULT", "").strip().lower() or cls.music_default
        if music_default not in music_models.ids():
            errors.append(f"STUDIO_MUSIC_DEFAULT={music_default!r} must be one of: {', '.join(music_models.ids())}.")
            music_default = cls.music_default
        builder_llm = env.get("STUDIO_BUILDER_LLM", "").strip().lower() or cls.builder_llm
        if builder_llm not in BUILDER_LLMS:
            errors.append(f"STUDIO_BUILDER_LLM={builder_llm!r} must be one of: {', '.join(BUILDER_LLMS)}.")
            builder_llm = cls.builder_llm

        # Speech (DESIGN.md §38.10). A model path is set per engine by STUDIO_SPEECH_<ID>_MODEL, the id in capitals with its hyphens as underscores; any
        # such variable is accepted here, and the registry decides which engines exist, so this file never names one.
        speech_models = tuple(sorted(
            (match.group(1).lower().replace("_", "-"), value.strip())
            for name, value in env.items()
            if (match := re.fullmatch(r"STUDIO_SPEECH_([A-Z0-9_]+)_MODEL", name)) and value.strip()
        ))
        speech_engines = tuple(e.strip().lower() for e in env.get("STUDIO_SPEECH_ENGINES", "").split(",") if e.strip())
        if speech_engines:
            from .speech.registry import FAKE_ENGINES, REAL_ENGINES

            unknown = [e for e in speech_engines if e not in REAL_ENGINES and e not in FAKE_ENGINES]
            if unknown:
                errors.append(f"STUDIO_SPEECH_ENGINES names an engine that does not exist: {', '.join(unknown)} "
                              f"(the engines are: {', '.join(REAL_ENGINES)}).")
                speech_engines = tuple(e for e in speech_engines if e not in unknown)

        # Video (DESIGN.md §46.12). The two command settings are split like a shell command line; a name that is not one of the program's own values is refused by name.
        try:
            video_command = tuple(shlex.split(env.get("STUDIO_VIDEO_COMMAND", "")))
        except ValueError as exc:  # an unclosed quote
            errors.append(f"STUDIO_VIDEO_COMMAND is not a command line ({exc}).")
            video_command = ()
        try:
            video_extra_args = tuple(shlex.split(env.get("STUDIO_VIDEO_EXTRA_ARGS", "")))
        except ValueError as exc:
            errors.append(f"STUDIO_VIDEO_EXTRA_ARGS is not a list of arguments ({exc}).")
            video_extra_args = ()
        video_quantization = env.get("STUDIO_VIDEO_QUANTIZATION", "").strip().lower() or cls.video_quantization
        if video_quantization not in VIDEO_QUANTIZATIONS:
            errors.append(f"STUDIO_VIDEO_QUANTIZATION={video_quantization!r} must be one of: {', '.join(VIDEO_QUANTIZATIONS)}.")
            video_quantization = cls.video_quantization
        video_offload = env.get("STUDIO_VIDEO_OFFLOAD", "").strip().lower() or cls.video_offload
        if video_offload not in VIDEO_OFFLOADS:
            errors.append(f"STUDIO_VIDEO_OFFLOAD={video_offload!r} must be one of: {', '.join(VIDEO_OFFLOADS)}.")
            video_offload = cls.video_offload

        pipeline = env.get("STUDIO_PIPELINE", "real").strip().lower()
        if pipeline not in PIPELINES:
            errors.append(f"STUDIO_PIPELINE={pipeline!r} must be one of: {', '.join(PIPELINES)}.")
            pipeline = "real"

        allowed_hosts = tuple(
            h.strip().lower() for h in env.get("STUDIO_ALLOWED_HOSTS", "").split(",") if h.strip()
        )

        if env.get("STUDIO_TOKEN", "").strip():
            errors.append(
                "STUDIO_TOKEN is reserved for a future shared-password feature and is not implemented yet. "
                "Unset it; setting it would NOT protect the server."
            )

        settings = cls(
            model=text("STUDIO_MODEL", cls.model),
            data_dir=Path(text("STUDIO_DATA_DIR", str(cls.data_dir))).expanduser(),
            pipeline=pipeline,
            host=text("STUDIO_HOST", cls.host),
            port=integer("STUDIO_PORT", cls.port, 1, 65535),
            allowed_hosts=allowed_hosts,
            idle_timeout_min=number("STUDIO_IDLE_TIMEOUT_MIN", cls.idle_timeout_min, 0, 1440),
            queue_cap=integer("STUDIO_QUEUE_CAP", cls.queue_cap, 1, 1000),
            retention_days=integer("STUDIO_RETENTION_DAYS", cls.retention_days, 0, 36500),
            bin_days=integer("STUDIO_BIN_DAYS", cls.bin_days, 0, 36500),
            max_images_per_run=integer("STUDIO_MAX_IMAGES_PER_RUN", cls.max_images_per_run, 1, 64),
            max_prompt_chars=integer("STUDIO_MAX_PROMPT_CHARS", cls.max_prompt_chars, 100, 100_000),
            max_upload_mb=integer("STUDIO_MAX_UPLOAD_MB", cls.max_upload_mb, 1, 200),
            max_input_images=integer("STUDIO_MAX_INPUT_IMAGES", cls.max_input_images, 1, 10),
            max_master_mb=integer("STUDIO_MAX_MASTER_MB", cls.max_master_mb, 1, 20000),
            max_master_mp=integer("STUDIO_MAX_MASTER_MP", cls.max_master_mp, 1, 2000),
            local_edit_hint=hint("STUDIO_LOCAL_EDIT_HINT", cls.local_edit_hint),
            upload_ttl_hours=integer("STUDIO_UPLOAD_TTL_HOURS", cls.upload_ttl_hours, 1, 720),
            draft_size=integer("STUDIO_DRAFT_SIZE", cls.draft_size, 256, 1024),
            draft_steps=integer("STUDIO_DRAFT_STEPS", cls.draft_steps, 1, 100),
            edit_warn_units=integer("STUDIO_EDIT_WARN_UNITS", cls.edit_warn_units, 0, 1000),
            min_free_gb=optional_float("STUDIO_MIN_FREE_GB", 0.0),
            cpu_offload=boolean("STUDIO_CPU_OFFLOAD", cls.cpu_offload),
            variations_from_picture=boolean("STUDIO_VARIATIONS_FROM_PICTURE", cls.variations_from_picture),
            tag_suggestions=integer("STUDIO_TAG_SUGGESTIONS", cls.tag_suggestions, 0, 8),
            hub_mode=hub("STUDIO_LOCAL_FILES_ONLY", cls.hub_mode),
            music_model=text("STUDIO_MUSIC_MODEL", cls.music_model),
            music_model_stable_audio=text("STUDIO_MUSIC_MODEL_STABLE_AUDIO", cls.music_model_stable_audio),
            music_model_ace_step=text("STUDIO_MUSIC_MODEL_ACE_STEP", cls.music_model_ace_step),
            music_stable_audio_dtype=music_sa_dtype,
            music_default=music_default,
            music_ace_instrumental=music_ace,
            music_min_free_gb=optional_float("STUDIO_MUSIC_MIN_FREE_GB", 0.0),
            music_max_seconds=integer("STUDIO_MUSIC_MAX_SECONDS", cls.music_max_seconds, 10, 600),
            music_max_tracks=integer("STUDIO_MUSIC_MAX_TRACKS", cls.music_max_tracks, 1, 8),
            music_libs=Path(env["STUDIO_MUSIC_LIBS"]).expanduser() if env.get("STUDIO_MUSIC_LIBS", "").strip() else None,
            image_models_dir=Path(env["STUDIO_IMAGE_MODELS_DIR"]).expanduser() if env.get("STUDIO_IMAGE_MODELS_DIR", "").strip() else None,
            image_libs=Path(env["STUDIO_IMAGE_LIBS"]).expanduser() if env.get("STUDIO_IMAGE_LIBS", "").strip() else None,
            upscaler_model=Path(env["STUDIO_UPSCALER_MODEL"]).expanduser() if env.get("STUDIO_UPSCALER_MODEL", "").strip() else None,
            upscaler_device=upscaler_device,
            vector_job_command=vector_job_command,
            ollama_url=ollama_url,
            ollama_model=env.get("STUDIO_OLLAMA_MODEL", "").strip() or cls.ollama_model,  # (empty, as compose passes an unset one, is the default)
            ollama_vision_model=env.get("STUDIO_OLLAMA_VISION_MODEL", "").strip(),
            ollama_keep_alive=keep_alive,
            ollama_num_ctx=integer("STUDIO_OLLAMA_NUM_CTX", cls.ollama_num_ctx, 512, 1_048_576),
            ollama_think=ollama_think,
            ollama_timeout_s=integer("STUDIO_OLLAMA_TIMEOUT_S", cls.ollama_timeout_s, 5, 3600),
            ollama_max_reply_s=integer("STUDIO_OLLAMA_MAX_REPLY_S", cls.ollama_max_reply_s, 10, 7200),
            builder_at_once=integer("STUDIO_BUILDER_AT_ONCE", cls.builder_at_once, 1, 4),
            builder_llm=builder_llm,
            speech_engines=speech_engines,
            speech_libs=Path(env["STUDIO_SPEECH_LIBS"]).expanduser() if env.get("STUDIO_SPEECH_LIBS", "").strip() else None,
            speech_models=speech_models,
            speech_min_free_gb=optional_float("STUDIO_SPEECH_MIN_FREE_GB", 0.0),
            speech_gpu_fraction=number("STUDIO_SPEECH_GPU_FRACTION", cls.speech_gpu_fraction, 0.05, 0.9),
            speech_max_chars=integer("STUDIO_SPEECH_MAX_CHARS", cls.speech_max_chars, 1000, 20_000_000),
            speech_part_max_chars=integer("STUDIO_SPEECH_PART_MAX_CHARS", cls.speech_part_max_chars, 500, 200_000),
            speech_max_upload_mb=integer("STUDIO_SPEECH_MAX_UPLOAD_MB", cls.speech_max_upload_mb, 1, 500),
            speech_fetch_max_mb=integer("STUDIO_SPEECH_FETCH_MAX_MB", cls.speech_fetch_max_mb, 1, 100),
            speech_fetch_timeout_s=integer("STUDIO_SPEECH_FETCH_TIMEOUT_S", cls.speech_fetch_timeout_s, 2, 120),
            speech_pause_ms=integer("STUDIO_SPEECH_PAUSE_MS", cls.speech_pause_ms, 0, 3000),
            speech_voice_min_seconds=integer("STUDIO_SPEECH_VOICE_MIN_SECONDS", cls.speech_voice_min_seconds, 1, 120),
            speech_voice_max_seconds=integer("STUDIO_SPEECH_VOICE_MAX_SECONDS", cls.speech_voice_max_seconds, 5, 600),
            speech_recording_max_mb=integer("STUDIO_SPEECH_RECORDING_MAX_MB", cls.speech_recording_max_mb, 1, 200),
            speech_ffmpeg=text("STUDIO_SPEECH_FFMPEG", cls.speech_ffmpeg),
            speech_decode_timeout_s=integer("STUDIO_SPEECH_DECODE_TIMEOUT_S", cls.speech_decode_timeout_s, 2, 300),
            speech_temp_hours=integer("STUDIO_SPEECH_TEMP_HOURS", cls.speech_temp_hours, 1, 720),
            speech_audiobook_kbps=integer("STUDIO_SPEECH_AUDIOBOOK_KBPS", cls.speech_audiobook_kbps, 16, 320),
            video_ltx_dir=Path(env["STUDIO_VIDEO_LTX_DIR"].strip()).expanduser() if env.get("STUDIO_VIDEO_LTX_DIR", "").strip() else None,
            video_models_dir=Path(env["STUDIO_VIDEO_MODELS_DIR"].strip()).expanduser() if env.get("STUDIO_VIDEO_MODELS_DIR", "").strip() else None,
            video_transformer=env.get("STUDIO_VIDEO_TRANSFORMER", "").strip(),
            video_text_encoder=env.get("STUDIO_VIDEO_TEXT_ENCODER", "").strip(),
            video_video_vae=env.get("STUDIO_VIDEO_VIDEO_VAE", "").strip(),
            video_audio_vae=env.get("STUDIO_VIDEO_AUDIO_VAE", "").strip(),
            video_upsampler=env.get("STUDIO_VIDEO_UPSAMPLER", "").strip(),
            video_command=video_command,
            video_python=Path(env["STUDIO_VIDEO_PYTHON"].strip()).expanduser() if env.get("STUDIO_VIDEO_PYTHON", "").strip() else None,
            video_libs=Path(env["STUDIO_VIDEO_LIBS"].strip()).expanduser() if env.get("STUDIO_VIDEO_LIBS", "").strip() else None,
            video_extra_args=video_extra_args,
            video_min_free_gb=optional_float("STUDIO_VIDEO_MIN_FREE_GB", 0.0),
            video_min_free_disk_gb=number("STUDIO_VIDEO_MIN_FREE_DISK_GB", cls.video_min_free_disk_gb, 0, 100_000),
            video_max_seconds=integer("STUDIO_VIDEO_MAX_SECONDS", cls.video_max_seconds, 1, 300),
            video_quantization=video_quantization,
            video_offload=video_offload,
            video_timeout_min=integer("STUDIO_VIDEO_TIMEOUT_MIN", cls.video_timeout_min, 0, 1440),
            video_ffmpeg=text("STUDIO_VIDEO_FFMPEG", cls.video_ffmpeg),
            video_ffprobe=text("STUDIO_VIDEO_FFPROBE", cls.video_ffprobe),
            fake_step_delay_ms=integer("STUDIO_FAKE_STEP_DELAY_MS", cls.fake_step_delay_ms, 0, 10_000),
            static_dir=Path(env["STUDIO_STATIC_DIR"]).expanduser() if env.get("STUDIO_STATIC_DIR", "").strip() else None,
        )
        if settings.draft_size % 32:
            errors.append(f"STUDIO_DRAFT_SIZE={settings.draft_size} must be a multiple of 32 (the model needs it).")
        if settings.speech_voice_min_seconds >= settings.speech_voice_max_seconds:
            errors.append("STUDIO_SPEECH_VOICE_MIN_SECONDS must be smaller than STUDIO_SPEECH_VOICE_MAX_SECONDS.")
        if settings.speech_part_max_chars > settings.speech_max_chars:
            errors.append("STUDIO_SPEECH_PART_MAX_CHARS must not be larger than STUDIO_SPEECH_MAX_CHARS.")
        if settings.ollama_max_reply_s < settings.ollama_timeout_s:
            errors.append("STUDIO_OLLAMA_MAX_REPLY_S must not be smaller than STUDIO_OLLAMA_TIMEOUT_S (the cap on a whole reply is the longer of the two limits).")
        if errors:
            raise ConfigError("Invalid configuration:\n  - " + "\n  - ".join(errors))
        return settings
