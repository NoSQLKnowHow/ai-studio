"""The generic image pipeline: any text-to-image model that diffusers can load and that a manifest (`imagemodels.py`, DESIGN.md §52) describes. Runs in the worker only.

Qwen-Image-2.1 has a pipeline of its own (`real.py`) because it does more: Edit with several pictures, masks, a see-through background. The other models make a picture from words, and
almost every text-to-image pipeline in diffusers is called the same way:

    pipe(prompt=..., height=..., width=..., num_inference_steps=..., generator=..., <guidance>=..., negative_prompt=..., callback_on_step_end=...)

The manifest says which class loads the repository, which argument is its guidance (`guidance_scale` for most, `true_cfg_scale` for Qwen) and any fixed extras (`use_pe: false`). This module
makes that call, and says in words, before any weights are loaded, when a manifest asks for something the installed diffusers' pipeline does not take (the lesson of Stable Audio 3.0,
§51.12: a model that cannot work should say so at start-up, in the person's words, not as a stack trace on the first picture).
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from PIL import Image

from ..imagemodels import ImageModel
from .base import ImageJob, PipelineError, PipelineLoadError, PipelineUnavailable, StepCallback
from .hub import load_with_hub_mode
from .real import REBUILD_HINT, device_info, import_runtime, require_gpu, translate_generation_error, translate_load_error

log = logging.getLogger("studio.pipelines.diffusers_image")


def signature_problem(model: ImageModel, pipeline_cls: Any) -> str | None:
    """What is wrong between the manifest and the real call signature of its pipeline class, in one sentence, or None when the call it will make is one the class takes. The arguments
    every call sets (the prompt, the size, the steps and the generator), the guidance argument and the negative prompt if the manifest says the model has them, and every fixed `call`
    argument must be parameters of `pipeline_cls.__call__`; a class that takes `**kwargs` takes anything, and is believed. Checked at start-up (before any weights load) and again at load."""
    try:
        params = inspect.signature(pipeline_cls.__call__).parameters
    except (TypeError, ValueError):
        return None  # it cannot be looked at; the first picture will say if the call is wrong
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return None
    wanted = ["prompt", "height", "width", "num_inference_steps", "generator", *model.call]
    if model.guidance is not None:
        wanted.append(model.guidance[0])
    if model.negative_prompt:
        wanted.append("negative_prompt")
    missing = [name for name in dict.fromkeys(wanted) if name not in params]
    if not missing:
        return None
    return (f"{model.pipeline_class} in this diffusers does not take {', '.join(repr(name) for name in missing)}, which the manifest of {model.name} ({model.file}) asks for. "
            f"The manifest may be wrong, or this diffusers may be older or newer than the one it was written for.")


def probe_model(model: ImageModel) -> dict[str, Any]:
    """The start-up check of one model (no weights): can its pipeline class be imported here, is a GPU visible, and is the call the manifest describes one the class takes? Raises
    PipelineError, whose words reach the Images tab beside the model's name."""
    torch, pipeline_cls = import_runtime(model.pipeline_class)
    require_gpu(torch)
    problem = signature_problem(model, pipeline_cls)
    if problem:
        raise PipelineUnavailable(problem, hint="Compare it with `python scripts/check_image_model.py " + model.repo + "`, which reads the repository and writes a manifest that fits.")
    import diffusers

    return {"pipeline": "real", "supports": supports_of(model, pipeline_cls), "device": device_info(torch), "diffusers": getattr(diffusers, "__version__", "?")}


def supports_of(model: ImageModel, pipeline_cls: Any) -> dict[str, bool]:
    """What this model can do, as the page's `supports` says it: the manifest's word, and whether the class reports progress."""
    try:
        params = inspect.signature(pipeline_cls.__call__).parameters
        var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        progress = var_kw or "callback_on_step_end" in params
    except (TypeError, ValueError):
        progress = False
    return {"negative_prompt": model.negative_prompt, "cfg_scale": model.guidance is not None, "step_progress": progress, "transparent": False, "edit": False, "resolution": False}


class DiffusersImagePipeline:
    name = "real"

    def __init__(self, model: ImageModel, cpu_offload: bool = False, hub_mode: str = "auto"):
        self.profile = model
        self.model = model.repo  # (the same name the other pipelines give the thing they load)
        self.cpu_offload = cpu_offload
        self.hub_mode = hub_mode
        self._pipe: Any = None
        self._torch: Any = None
        self._supports: dict[str, bool] = {}

    def download_plan(self) -> Any:
        from .progress import plan_for

        return plan_for(self.model, self.hub_mode)

    def load(self) -> dict[str, Any]:
        profile = self.profile
        torch, pipeline_cls = import_runtime(profile.pipeline_class)
        require_gpu(torch)
        problem = signature_problem(profile, pipeline_cls)
        if problem:
            raise PipelineLoadError(problem, hint=REBUILD_HINT)
        dtype = getattr(torch, profile.dtype)
        log.info("loading %s (%s, %s%s, files: %s)", profile.repo, profile.name, profile.dtype, ", model CPU offload" if self.cpu_offload else "", self.hub_mode)

        def fetch(offline: bool) -> Any:
            kwargs: dict[str, Any] = {"dtype": dtype}
            if offline:
                kwargs["local_files_only"] = True
            return pipeline_cls.from_pretrained(self.model, **kwargs)

        try:
            pipe = load_with_hub_mode(fetch, self.hub_mode, self.model)
            if self.cpu_offload:
                pipe.enable_model_cpu_offload()
            else:
                pipe.to("cuda")
        except Exception as exc:
            raise translate_load_error(exc, torch, self.hub_mode == "offline", setting=f"\"repo\" in {profile.file}") from exc
        configure = getattr(pipe, "set_progress_bar_config", None)
        if callable(configure):
            configure(disable=True)  # progress is reported through the protocol instead
        self._pipe, self._torch = pipe, torch
        self._supports = supports_of(profile, pipeline_cls)
        return {"pipeline": self.name, "supports": dict(self._supports), "device": device_info(torch)}

    def call_arguments(self, job: ImageJob, seed: int, on_step: StepCallback) -> dict[str, Any]:
        """The arguments of the pipeline call for one picture: what every call has, the model's guidance (the request's, else the manifest's usual), the negative prompt if the model
        takes one, the manifest's fixed arguments, and the progress callback if the class reports progress. Separate from `generate` so that a test can read the call without a GPU."""
        profile = self.profile
        kwargs: dict[str, Any] = {
            "prompt": job.prompt,
            "num_inference_steps": job.steps,
            "generator": self._torch.Generator("cuda").manual_seed(seed),
        }
        if job.width and job.height:
            kwargs["width"], kwargs["height"] = job.width, job.height
        if profile.guidance is not None:
            kwargs[profile.guidance[0]] = job.cfg_scale if job.cfg_scale is not None else profile.guidance[3]
        if profile.negative_prompt and job.negative_prompt:
            kwargs["negative_prompt"] = job.negative_prompt
        kwargs.update(profile.call)
        if self._supports.get("step_progress"):
            def callback(pipe: Any, step_index: int, timestep: Any, callback_kwargs: dict) -> dict:
                on_step(min(step_index + 1, job.steps), job.steps)
                return callback_kwargs

            kwargs["callback_on_step_end"] = callback
        return kwargs

    def generate(self, job: ImageJob, index: int, seed: int, on_step: StepCallback) -> Image.Image:
        if self._pipe is None:
            raise PipelineError("The model is not loaded.")
        if job.mode != "generate":
            raise PipelineError(f"{self.profile.name} makes pictures from text only; {job.mode} needs the studio's own model.")
        kwargs = self.call_arguments(job, seed, on_step)
        try:
            image = self._pipe(**kwargs).images[0]
        except Exception as exc:
            raise translate_generation_error(exc, self._torch) from exc
        if not self._supports.get("step_progress"):
            on_step(job.steps, job.steps)
        return image.convert("RGB") if image.mode not in ("RGB", "RGBA") else image
