"""The music models the Music tab can use (DESIGN.md §51): what each can do, in one place that the server, the worker and the tests share.

MiniMax-Music3 was the only one until 1.31. Two more were added because of what was heard of it: it sounded mediocre, it sang when it was asked not to, and the track was always shorter than
the length set (its language model decides when the piece is over: the length is only an upper bound, DESIGN.md §51.1). Stable Audio 3.0 makes instrumentals only and makes exactly the length
asked for; ACE-Step 1.5 makes exactly the length asked for, up to ten minutes, and is instrumental when it is given no lyrics. All three run in the music worker with the same `diffusers`
(0.40.0 has a pipeline for each), one model in memory at a time.

This module imports nothing heavy and nothing of the studio but `config`, so the API process and the worker both use it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

MINIMAX = "minimax-music3"
STABLE_AUDIO = "stable-audio-3"
ACE_STEP = "ace-step"

# Stability AI does not publish Stable Audio 3.0 in diffusers' format (its Hugging Face repo holds `model.safetensors` and `model_config.json`: no `model_index.json`, so
# `from_pretrained("stabilityai/stable-audio-3-medium")` answers 404; diffusers' own documentation says so). The studio loads a converted copy instead, from the folder that
# `scripts/convert_stable_audio_3.py` writes: under `/models`, which the container keeps in the person's Hugging Face cache folder (DESIGN.md 51.12).
CONVERTED_STABLE_AUDIO = "/models/stable-audio-3-diffusers"

STRUCTURED = "structured"  # MiniMax's own "Structured Caption": Global Metadata / Arrangement sections (§26.2)
PLAIN = "plain"  # one line of plain words, as the other two models' cards write theirs ("A dream-like Synthpop instrumental ... 120 BPM")


@dataclass(frozen=True)
class MusicModel:
    id: str
    name: str  # as the page shows it
    url: str  # the model's page, for the licence
    default_repo: str  # the Hugging Face id the studio loads unless a setting says another
    lyrics: bool  # can sing words; False = instrumental only (a request with lyrics is refused, in words)
    exact_length: bool  # the track is as long as asked; False = the length asked is an upper bound and the model may stop sooner
    compose: bool  # makes a track in two stages, composing (a language model writes the frames) and rendering; False = rendering steps only (a diffusion model)
    max_seconds: int  # the longest the model can make (a setting may allow less)
    steps: tuple[int, int, int]  # the fewest, the most, and the usual number of steps
    description: str  # how its description is written on the page: STRUCTURED or PLAIN
    gated: bool  # the files need a Hugging Face login and acceptance of the model's terms
    licence: str  # one sentence for the page: what a person should know before sharing what it makes
    fake_id: str  # the id the fake pipeline reports (so that the model filter and tests can tell the three apart)
    diffusers: bool = False  # loaded with diffusers' `from_pretrained`, which reads `model_index.json` at the root of the repo or folder it is given
    converted_by: str = ""  # a script of this repository that makes the folder the model loads from, when its Hub repo is NOT in diffusers' format (Stable Audio 3.0)


MODELS: tuple[MusicModel, ...] = (
    MusicModel(
        id=MINIMAX, name="MiniMax-Music3", url="https://huggingface.co/MiniMaxAI/MiniMax-Music3", default_repo="MiniMaxAI/MiniMax-Music3",
        lyrics=True, exact_length=False, compose=True, max_seconds=360, steps=(10, 60, 30), description=STRUCTURED, gated=False,
        licence="MiniMax-Music3 Community License: say that music made with it is machine-generated when you share it publicly.", fake_id="fake-music",
    ),
    MusicModel(
        id=STABLE_AUDIO, name="Stable Audio 3.0", url="https://huggingface.co/stabilityai/stable-audio-3-medium", default_repo=CONVERTED_STABLE_AUDIO,
        lyrics=False, exact_length=True, compose=False, max_seconds=380, steps=(4, 32, 8), description=PLAIN, gated=True,
        licence="Stability AI Community License: you own what it makes; a business with over US$1 million a year in revenue needs a licence from Stability. "
                "The files are gated: accept the terms on Hugging Face and give the studio your HF_TOKEN.",
        fake_id="fake-stable-audio-3", diffusers=True, converted_by="scripts/convert_stable_audio_3.py",
    ),
    MusicModel(
        id=ACE_STEP, name="ACE-Step 1.5", url="https://huggingface.co/ACE-Step/acestep-v15-xl-turbo-diffusers", default_repo="ACE-Step/acestep-v15-xl-turbo-diffusers",
        lyrics=True, exact_length=True, compose=False, max_seconds=600, steps=(4, 60, 8), description=PLAIN, gated=False,
        licence="MIT: use what it makes as you like.", fake_id="fake-ace-step", diffusers=True,
    ),
)

BY_ID = {model.id: model for model in MODELS}
DEFAULT_ID = MINIMAX


class UnknownMusicModel(ValueError):
    """A model id the studio does not have."""


def ids() -> tuple[str, ...]:
    return tuple(model.id for model in MODELS)


def info(model_id: Optional[str]) -> MusicModel:
    """The model with this id; an empty id is the studio's default model. Raises UnknownMusicModel."""
    if not model_id:
        return BY_ID[DEFAULT_ID]
    try:
        return BY_ID[model_id]
    except KeyError:
        raise UnknownMusicModel(f"There is no music model {model_id!r}; use one of: {', '.join(ids())}.") from None


def max_seconds_for(model: MusicModel, setting: int) -> int:
    """The longest a track of this model may be: what the model can do, or the person's own limit (`STUDIO_MUSIC_MAX_SECONDS`) when that is lower."""
    return min(model.max_seconds, setting)


def is_folder(value: str) -> bool:
    """Whether a model setting names a folder on this machine rather than a Hugging Face id ("org/name"): a path starts with "/", "./", "../" or "~", or is a folder that exists."""
    text = (value or "").strip()
    return text.startswith(("/", "./", "../", "~")) or Path(text).expanduser().is_dir()


def convert_words(model: MusicModel) -> tuple[str, str]:
    """What to tell a person whose model needs converting, as (the reason, what to do): said once here so the page, the queue and the worker all say the same."""
    reason = (f"Stability AI publishes {model.name} in its own format, and the studio loads it as a diffusers model, so it has to be converted once "
              "(about 10 GB, from the files you have the licence for) into the copy the studio uses. That has not been done yet.")
    hint = (f"Run this once: docker compose exec studio python /app/{model.converted_by}  (it needs your HF_TOKEN in .env, and takes a while). "
            "When it ends, reload this page: nothing else to restart.")
    return reason, hint


def layout_problem(model: MusicModel, repo: str) -> Optional[tuple[str, str]]:
    """Why the place a model is set to load from cannot be loaded, as (the reason, what to do), or None when nothing is wrong *that can be told without the network*.

    Only a local FOLDER is judged here (a stat, no network): diffusers' `from_pretrained` needs `model_index.json` in it. A Hugging Face id is judged when it loads (it takes a question to
    the Hub), by the pipeline itself. A model that does not load through diffusers (MiniMax-Music3) is never judged."""
    if not model.diffusers or not is_folder(repo):
        return None
    folder = Path(repo.strip()).expanduser()
    if (folder / "model_index.json").is_file():
        return None
    if model.converted_by:
        return convert_words(model)
    if not folder.is_dir():
        return (f"The folder {folder} for {model.name} does not exist.", "Set STUDIO_MUSIC_MODEL_ACE_STEP to a Hugging Face id or to a diffusers folder that has a model_index.json.")
    return (f"The folder {folder} for {model.name} is not a diffusers model: it has no model_index.json.", "Point the setting at the folder that has model_index.json in it.")
