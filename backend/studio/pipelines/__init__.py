"""Image pipelines. Imported only by the worker process (the real one pulls in PyTorch)."""

from __future__ import annotations

from typing import Any

from .base import (
    Canceled, ImageJob, MusicJob, MusicResult, OutOfMemory, Pipeline, PipelineError, PipelineLoadError, PipelineUnavailable,
)

__all__ = [
    "Canceled", "ImageJob", "MusicJob", "MusicResult", "OutOfMemory", "Pipeline", "PipelineError", "PipelineLoadError",
    "PipelineUnavailable", "make_pipeline", "probe_pipeline",
]

KINDS = ("image", "music", "speech", "video")  # which model a worker holds (DESIGN.md §26.4, §38.3, §46.6)


def _real_music(engine: str) -> Any:
    """The class of the real pipeline of a music model (DESIGN.md §51): MiniMax-Music3's, or one of the two single-pipeline diffusers models'. Each class has a `probe()`."""
    from .. import musicmodels

    chosen = musicmodels.info(engine).id
    if chosen == musicmodels.STABLE_AUDIO:
        from .real_music_diffusers import RealStableAudioMusic

        return RealStableAudioMusic
    if chosen == musicmodels.ACE_STEP:
        from .real_music_diffusers import RealAceStepMusic

        return RealAceStepMusic
    from .real_music import RealMusicPipeline

    return RealMusicPipeline


def _image_profile(engine: str, engine_config: Any) -> Any:
    """The profile of the image model a worker holds (`imagemodels.ImageModel`), from what the server told it (`--engine-config`, DESIGN.md §52.4): the worker never reads the person's
    folder itself. Raises ValueError when the server did not say, or said something that is not a profile of the model it was started for."""
    from ..imagemodels import ImageModel

    try:
        model = ImageModel.from_dict(engine_config or {})
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"The image model {engine!r} was started without its profile ({type(exc).__name__}: {exc}).") from exc
    if model.id != engine:
        raise ValueError(f"The image model {engine!r} was given the profile of {model.id!r}.")
    return model


def probe_pipeline(name: str, kind: str = "image", engine: str = "", engine_config: Any = None) -> dict[str, Any]:
    """Cheap capability check without loading weights. Raises PipelineError. A speech or video worker is asked about one engine (DESIGN.md §38.3, §46.6); a video engine is also given
    what the server says of its environment (`engine_config`, as `Settings.video_engine_config` makes it)."""
    if kind == "video":
        from ..video.engine import EngineConfig
        from ..video.registry import probe_engine as probe_video_engine

        return probe_video_engine(engine, EngineConfig.from_dict(engine_config))
    if kind == "speech":
        from ..speech.registry import probe_engine

        return probe_engine(engine)
    if kind == "music":  # one music model (DESIGN.md §51): `engine` is its id, empty for the studio's default
        if name == "fake":
            from .fake_music import FakeMusicPipeline

            return FakeMusicPipeline.probe(engine)
        return _real_music(engine).probe()
    if engine:  # another image model than the studio's own (DESIGN.md §52): its profile is what the server says of it in `engine_config`
        model = _image_profile(engine, engine_config)
        if name == "fake":
            from .fake import FakePipeline

            return FakePipeline.probe(model)
        from .diffusers_image import probe_model

        return probe_model(model)
    if name == "fake":
        from .fake import FakePipeline

        return FakePipeline.probe()
    from .real import probe

    return probe()


def make_pipeline(name: str, *, model: str, cpu_offload: bool, hub_mode: str, fake_step_delay_ms: int, kind: str = "image",
                  engine: str = "", variant: str = "", engine_config: Any = None) -> Any:
    if kind == "video":  # one video engine in one of its variants (DESIGN.md §46.6); `name` only says whether the fake may be used
        from ..video.engine import EngineConfig
        from ..video.registry import engine_ids, make_engine

        if engine not in engine_ids(name):
            raise ValueError(f"The {engine!r} video engine does not go with the {name!r} pipeline.")
        return make_engine(engine, EngineConfig.from_dict(engine_config, step_delay_ms=fake_step_delay_ms if name == "fake" else 0, hub_mode=hub_mode), variant)
    if kind == "speech":  # one speech engine in one of its variants (DESIGN.md §38.3); `name` only says whether the fakes may be used
        from ..speech.engine import EngineSettings
        from ..speech.registry import info, make_engine

        if (name == "fake") != engine.startswith("fake"):
            raise ValueError(f"The {engine!r} speech engine does not go with the {name!r} pipeline.")
        return make_engine(engine, EngineSettings(variant=variant or info(engine).preset_variant, model=model, hub_mode=hub_mode,
                                                  step_delay_ms=fake_step_delay_ms if name == "fake" else 0))
    if kind == "music":
        if name == "fake":
            from .fake_music import FakeMusicPipeline

            return FakeMusicPipeline(step_delay_ms=fake_step_delay_ms, engine=engine)
        if name == "real":
            return _real_music(engine)(model, hub_mode=hub_mode)
        raise ValueError(f"Unknown pipeline {name!r}")
    if engine:  # another image model than the studio's own (DESIGN.md §52)
        model = _image_profile(engine, engine_config)
        if name == "fake":
            from .fake import FakePipeline

            return FakePipeline(step_delay_ms=fake_step_delay_ms, model=model)
        if name == "real":
            from .diffusers_image import DiffusersImagePipeline

            return DiffusersImagePipeline(model, cpu_offload=cpu_offload, hub_mode=hub_mode)
        raise ValueError(f"Unknown pipeline {name!r}")
    if name == "fake":
        from .fake import FakePipeline

        return FakePipeline(step_delay_ms=fake_step_delay_ms)
    if name == "real":
        from .real import RealPipeline

        return RealPipeline(model, cpu_offload=cpu_offload, hub_mode=hub_mode)
    raise ValueError(f"Unknown pipeline {name!r}")
