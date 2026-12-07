"""The image models the Images tab can use (DESIGN.md §52): what each one is and can do, in one place that the server, the worker, the page's capabilities and the tests share.

Until 1.32 the studio had one image model, Qwen-Image-2.1, and its numbers (the sizes it was trained on, the grid of 32 pixels, the steps, the guidance) were constants in `presets.py`.
Now a model is a **profile** (`ImageModel`), and the profile of Qwen-Image-2.1 is built from those very constants, so a run that names no model is checked and made exactly as before.

**Adding a model is adding a file.** Every other model is a small JSON manifest, read at start-up from two folders: `studio/image_models/` (the ones the studio ships) and the person's own folder
(`STUDIO_IMAGE_MODELS_DIR`, by default `<data dir>/image-models`, which in the container is the `./data` folder on the host, so a file put there survives a rebuild and needs no code change). A
manifest says which diffusers pipeline class loads the repository, the sizes it is good at, its steps and its guidance, and what it can't do. `scripts/check_image_model.py` reads a Hugging
Face repository and writes the manifest for it, and says before a long download whether this build of diffusers can run it at all (the lesson of Stable Audio 3.0, §51.12: a repository that is
not in diffusers' format answers a bare 404, and nobody knew until the first real try).

What a manifest can't do: a model that needs its own code (a different way to call it, a second model to load first) needs an *adapter*, which is Python, and so a change to the studio. The generic
adapter (`pipelines/diffusers_image.py`) calls `pipeline_class.from_pretrained(repo)` and then `pipe(prompt=..., height=..., width=..., num_inference_steps=..., generator=...)` with the
guidance and negative prompt if the manifest says it takes them, which is how most text-to-image pipelines in diffusers are called. It makes pictures from TEXT: editing, transparent output and
masks (Edit mode, §21, §48) stay with Qwen-Image-2.1, and a request that asks another model for them is refused in words.

This module imports nothing heavy (no torch, no numpy) and nothing of the studio but `presets`, so the API process and the worker both use it.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field, fields
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from . import presets as P

log = logging.getLogger("studio.imagemodels")

DEFAULT_ID = "qwen-image-2.1"  # the model every run that names none uses, and the one the studio has always had (§52.9)
SHIPPED_DIR = Path(__file__).with_name("image_models")  # the manifests the studio ships

_ID = re.compile(r"^[a-z0-9][a-z0-9.-]{1,39}$")  # (dots are allowed: the studio's own id, "qwen-image-2.1", has one, and a version number is how a person names the next release)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LIBS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")
_ASPECT = re.compile(r"^[1-9][0-9]?:[1-9][0-9]?$")
_DTYPES = ("bfloat16", "float16", "float32")
# the arguments the generic adapter sets itself: a manifest's fixed `call` arguments may not take them (it would change what a request asks for, behind its back)
RESERVED_CALL_ARGUMENTS = frozenset({
    "prompt", "negative_prompt", "height", "width", "num_inference_steps", "generator", "callback_on_step_end", "callback_on_step_end_tensor_inputs", "output_type", "return_dict",
    "image", "num_images_per_prompt", "latents", "prompt_embeds", "negative_prompt_embeds",
})


class ManifestError(ValueError):
    """A manifest that cannot be used, in words that name the file and the field, shown to the person who wrote it."""


class UnknownImageModel(ValueError):
    """A model id the studio does not have."""


@dataclass(frozen=True)
class ImageModel:
    id: str
    name: str  # as the page shows it
    repo: str  # the Hugging Face id (or a folder) it is loaded from
    pipeline_class: str  # the diffusers class: "QwenImage21Pipeline", "ZImagePipeline"...
    adapter: str  # "qwen" (the studio's own, with Edit, masks and transparent output) or "diffusers" (the generic one: text to picture)
    dtype: str
    licence: str  # one sentence for the page: what a person should know before using what it makes
    licence_url: str
    gated: bool  # the files need a Hugging Face login and acceptance of the model's terms
    size_gb: float  # what the first load downloads
    min_free_gb: Optional[float]  # refuse to load it with less memory than this free (None = no check)
    aspect_ratios: dict[str, tuple[int, int]]  # each shape's (width, height) at the size this model is good at
    default_aspect: str
    size_multiple: int  # the grid the pipeline works on: a size off it would quietly make a different one
    size_min: int
    size_max: int
    max_pixels: int
    steps: tuple[int, int, int]  # fewest, most, usual
    guidance: Optional[tuple[str, float, float, float]]  # (the pipeline's argument, the least, the most, the usual) or None = no guidance setting
    negative_prompt: bool
    edit: bool  # Edit mode, masks, several reference pictures
    transparent: bool  # a picture with a see-through background
    call: dict[str, Any] = field(default_factory=dict)  # fixed arguments of the pipeline call (the generic adapter)
    libs: str = ""  # a folder (under `STUDIO_IMAGE_LIBS`) holding its own diffusers, when the image worker's is too old for it; "" = the image worker's
    notes: str = ""
    source: str = "shipped"  # "built-in" (Qwen-Image-2.1), "shipped" (a file of the studio) or "yours" (a file in the person's folder)
    file: str = ""  # the manifest's file name, for messages
    fake_id: str = ""  # the id the fake pipeline reports (so that the model filter and tests can tell models apart)

    def to_dict(self) -> dict[str, Any]:
        """The profile as plain JSON, which is how the server tells a worker process which model it holds (`--engine-config`): the worker is a separate process and is given the
        profile explicitly, so it never reads the person's folder itself and a server started with other settings than its environment (a test) is never contradicted."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ImageModel":
        """The profile `to_dict` made, after a trip through JSON (which turns every pair and triple into a list). Fields it does not know are ignored, so that a worker one release
        older than the server still starts."""
        known = {f.name for f in fields(cls)}
        values = {key: value for key, value in data.items() if key in known}
        values["aspect_ratios"] = {name: (int(pair[0]), int(pair[1])) for name, pair in values["aspect_ratios"].items()}
        values["steps"] = tuple(values["steps"])
        if values.get("guidance") is not None:
            values["guidance"] = tuple(values["guidance"])
        return cls(**values)

    @property
    def default_size(self) -> tuple[int, int]:
        return self.aspect_ratios[self.default_aspect]

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT_ID


def builtin_default(repo: str, min_free_gb: Optional[float]) -> ImageModel:
    """Qwen-Image-2.1, from the constants of `presets.py` and the settings, so nothing about it can differ from what the studio did before 1.32."""
    return ImageModel(
        id=DEFAULT_ID, name="Qwen-Image 2.1", repo=repo, pipeline_class="QwenImage21Pipeline", adapter="qwen", dtype="bfloat16",
        licence="Qwen-Image 2.1: Alibaba's research licence. Fine to use for yourself; read it before you sell what it makes.", licence_url="https://huggingface.co/Qwen/Qwen-Image-2.1",
        gated=False, size_gb=33.1, min_free_gb=min_free_gb, aspect_ratios=dict(P.ASPECT_RATIOS), default_aspect=P.DEFAULT_ASPECT, size_multiple=P.SIZE_MULTIPLE,
        size_min=P.SIZE_MIN, size_max=P.SIZE_MAX, max_pixels=P.MAX_PIXELS, steps=(P.STEPS_MIN, P.STEPS_MAX, P.DEFAULT_STEPS), guidance=("true_cfg_scale", P.CFG_MIN, P.CFG_MAX, 1.0),
        negative_prompt=True, edit=True, transparent=True, source="built-in", file="(built in)", fake_id="fake-pipeline",
        notes="The model the studio was made for: Generate, Edit with several pictures, local edits, TIFF masters and transparent pictures.",
    )


# ---------------------------------------------------------------------------------------------------------------------------- reading a manifest
def _at(where: str) -> str:
    """Where a problem is, as the person reads it: `mine.json: ` for the file, and `mine.json: in "steps", ` for a field inside one of its sections (`where` is "<file> <section>")."""
    file, _, section = where.partition(" ")
    return f"{file}: " + (f'in "{section}", ' if section else "")


def _field(data: dict[str, Any], key: str, kinds: tuple[type, ...], where: str, *, required: bool = True, default: Any = None) -> Any:
    """One field of a manifest, of the right kind, or a ManifestError that says which."""
    if key not in data:
        if required:
            raise ManifestError(f"{_at(where)}\"{key}\" is missing.")
        return default
    value = data[key]
    if isinstance(value, bool) and bool not in kinds:  # (True is an int in Python: a number field must not take it)
        raise ManifestError(f"{_at(where)}\"{key}\" must be {_kinds(kinds)}, not true/false.")
    if not isinstance(value, kinds):
        raise ManifestError(f"{_at(where)}\"{key}\" must be {_kinds(kinds)}.")
    return value


def _kinds(kinds: tuple[type, ...]) -> str:
    names = {str: "text", int: "a whole number", float: "a number", bool: "true or false", dict: "an object", list: "a list"}
    return " or ".join(names.get(kind, kind.__name__) for kind in kinds)


def parse_manifest(data: Any, *, source: str, file: str) -> ImageModel:
    """A manifest (the parsed JSON) as an `ImageModel`, or a ManifestError naming the file and the field. Every number is checked against what the pipeline can do, so that a typo is
    found when the studio starts and not as a wrong picture."""
    where = file
    if not isinstance(data, dict):
        raise ManifestError(f"{where}: a manifest is one JSON object.")
    model_id = _field(data, "id", (str,), where)
    if not _ID.match(model_id):
        raise ManifestError(f"{where}: \"id\" must be lower-case letters, digits, hyphens and dots (2 to 40 characters), such as \"z-image\"; it is {model_id!r}.")
    if model_id == DEFAULT_ID:
        raise ManifestError(f"{where}: \"{DEFAULT_ID}\" is the studio's own model and cannot be redefined; give this one another id.")
    name = _field(data, "name", (str,), where).strip()
    repo = _field(data, "repo", (str,), where).strip()
    pipeline_class = _field(data, "pipeline", (str,), where)
    if not name or not repo:
        raise ManifestError(f"{where}: \"name\" and \"repo\" must not be empty.")
    if not _IDENT.match(pipeline_class):
        raise ManifestError(f"{where}: \"pipeline\" must be the name of a diffusers class, such as \"ZImagePipeline\"; it is {pipeline_class!r}.")
    dtype = _field(data, "dtype", (str,), where, required=False, default="bfloat16")
    if dtype not in _DTYPES:
        raise ManifestError(f"{where}: \"dtype\" must be one of: {', '.join(_DTYPES)}.")
    licence = _field(data, "licence", (str,), where).strip()
    if not licence:
        raise ManifestError(f"{where}: \"licence\" must say, in a sentence, what a person should know before using what the model makes.")
    licence_url = _field(data, "licence_url", (str,), where, required=False, default="")
    gated = _field(data, "gated", (bool,), where, required=False, default=False)
    size_gb = float(_field(data, "size_gb", (int, float), where, required=False, default=0))
    free = _field(data, "min_free_gb", (int, float), where, required=False, default=None)
    min_free_gb = None if free is None else float(free)
    if size_gb < 0 or (min_free_gb is not None and min_free_gb < 0):
        raise ManifestError(f"{where}: \"size_gb\" and \"min_free_gb\" cannot be negative.")

    sizes = _field(data, "sizes", (dict,), where)
    multiple = _field(sizes, "multiple", (int,), f"{where} sizes")
    smallest = _field(sizes, "min", (int,), f"{where} sizes")
    largest = _field(sizes, "max", (int,), f"{where} sizes")
    megapixels = float(_field(sizes, "max_megapixels", (int, float), f"{where} sizes"))
    if not 8 <= multiple <= 128 or multiple & (multiple - 1):
        raise ManifestError(f"{where}: sizes \"multiple\" is the grid of the pipeline (8, 16, 32, 64 or 128); it is {multiple}.")
    if not 64 <= smallest < largest <= 16384:
        raise ManifestError(f"{where}: sizes need 64 <= min < max <= 16384; they are {smallest} and {largest}.")
    if not 0.1 <= megapixels <= 268:
        raise ManifestError(f"{where}: sizes \"max_megapixels\" must be between 0.1 and 268; it is {megapixels:g}.")
    max_pixels = int(megapixels * 1_000_000)
    shapes_raw = _field(sizes, "aspect_ratios", (dict,), f"{where} sizes")
    shapes: dict[str, tuple[int, int]] = {}
    for shape, pair in shapes_raw.items():
        if not _ASPECT.match(str(shape)):
            raise ManifestError(f"{where}: the shape {shape!r} must look like \"16:9\".")
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in pair)):
            raise ManifestError(f"{where}: the size of {shape} must be a list of two whole numbers, [width, height].")
        width, height = pair
        for label, value in (("width", width), ("height", height)):
            if not smallest <= value <= largest:
                raise ManifestError(f"{where}: the {label} of {shape} ({value}) is outside {smallest} to {largest}.")
            if value % multiple:
                raise ManifestError(f"{where}: the {label} of {shape} ({value}) is not a multiple of {multiple}: the pipeline would quietly make another size.")
        if width * height > max_pixels:
            raise ManifestError(f"{where}: {shape} is {width}x{height}, {width * height / 1e6:.2f} MP, more than the \"max_megapixels\" {megapixels:g}.")
        shapes[str(shape)] = (width, height)
    if not shapes:
        raise ManifestError(f"{where}: sizes need at least one shape in \"aspect_ratios\".")
    default_aspect = _field(sizes, "default_aspect", (str,), f"{where} sizes", required=False, default=P.DEFAULT_ASPECT if P.DEFAULT_ASPECT in shapes else next(iter(shapes)))
    if default_aspect not in shapes:
        raise ManifestError(f"{where}: \"default_aspect\" {default_aspect!r} is not one of the shapes: {', '.join(shapes)}.")

    steps_raw = _field(data, "steps", (dict,), where)
    fewest, most, usual = (_field(steps_raw, key, (int,), f"{where} steps") for key in ("min", "max", "default"))
    if not 1 <= fewest <= usual <= most <= 1000:
        raise ManifestError(f"{where}: steps need 1 <= min <= default <= max <= 1000; they are {fewest}, {usual}, {most}.")

    guidance: Optional[tuple[str, float, float, float]] = None
    if "guidance" in data and data["guidance"] is not None:
        g = _field(data, "guidance", (dict,), where)
        argument = _field(g, "param", (str,), f"{where} guidance")
        least, greatest, typical = (float(_field(g, key, (int, float), f"{where} guidance")) for key in ("min", "max", "default"))
        if not _IDENT.match(argument) or argument in RESERVED_CALL_ARGUMENTS:
            raise ManifestError(f"{where}: guidance \"param\" must be the name of the pipeline's guidance argument (such as \"guidance_scale\"); it is {argument!r}.")
        if not 0 <= least <= typical <= greatest <= 100:
            raise ManifestError(f"{where}: guidance needs 0 <= min <= default <= max <= 100; they are {least:g}, {typical:g}, {greatest:g}.")
        guidance = (argument, least, greatest, typical)

    negative_prompt = _field(data, "negative_prompt", (bool,), where, required=False, default=False)
    if _field(data, "edit", (bool,), where, required=False, default=False) or _field(data, "transparent", (bool,), where, required=False, default=False):
        raise ManifestError(f"{where}: the generic adapter makes pictures from text only: \"edit\" and \"transparent\" stay with {DEFAULT_ID}. Remove them (or write an adapter, which is a change to the studio).")
    call = _field(data, "call", (dict,), where, required=False, default={})
    for argument, value in call.items():
        if not _IDENT.match(str(argument)) or argument in RESERVED_CALL_ARGUMENTS or (guidance is not None and argument == guidance[0]):
            raise ManifestError(f"{where}: \"call\" cannot set {argument!r}: the studio sets that itself from the request.")
        if not isinstance(value, (str, int, float, bool)):
            raise ManifestError(f"{where}: \"call\" argument {argument!r} must be text, a number or true/false.")
    libs = _field(data, "libs", (str,), where, required=False, default="")
    if libs and not _LIBS.match(libs):
        raise ManifestError(f"{where}: \"libs\" must be the name of a folder under STUDIO_IMAGE_LIBS, such as \"diffusers-0.43\".")
    notes = _field(data, "notes", (str,), where, required=False, default="")
    return ImageModel(
        id=model_id, name=name, repo=repo, pipeline_class=pipeline_class, adapter="diffusers", dtype=dtype, licence=licence, licence_url=licence_url, gated=gated, size_gb=size_gb,
        min_free_gb=min_free_gb, aspect_ratios=shapes, default_aspect=default_aspect, size_multiple=multiple, size_min=smallest, size_max=largest, max_pixels=max_pixels,
        steps=(fewest, most, usual), guidance=guidance, negative_prompt=negative_prompt, edit=False, transparent=False, call=dict(call), libs=libs, notes=notes, source=source, file=file,
        fake_id=f"fake-{model_id}",
    )


@dataclass(frozen=True)
class Registry:
    """Every image model the studio knows (the built-in one first, then the shipped manifests, then the person's), and the manifests it could not read, with why."""

    models: dict[str, ImageModel]
    problems: tuple[tuple[str, str], ...] = ()  # (file, what is wrong with it)

    def ids(self) -> tuple[str, ...]:
        return tuple(self.models)

    def info(self, model_id: Optional[str]) -> ImageModel:
        """The model with this id; none (or empty) is the default model. Raises UnknownImageModel."""
        if not model_id:
            return self.models[DEFAULT_ID]
        try:
            return self.models[model_id]
        except KeyError:
            raise UnknownImageModel(f"There is no image model {model_id!r}; use one of: {', '.join(self.models)}.") from None


def _read_folder(folder: Optional[Path], source: str, models: dict[str, ImageModel], problems: list[tuple[str, str]]) -> None:
    """Add the manifests of one folder (sorted by name, so the result does not depend on the disk). A folder that is not there is not an error. A file that cannot be used is a problem
    reported by name, and the rest are still read: one typo must not take the Images tab down."""
    if folder is None or not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        label = f"{source}/{path.name}" if source == "yours" else path.name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append((label, f"{label}: could not be read as JSON ({exc})."))
            continue
        try:
            model = parse_manifest(data, source=source, file=label)
        except ManifestError as exc:
            problems.append((label, str(exc)))
            continue
        if model.id in models and models[model.id].source == "shipped" and source == "yours":
            log.info("the image model %s of %s replaces the studio's own manifest of that id", model.id, label)  # (a person may tune a shipped model's steps or sizes)
        elif model.id in models:
            problems.append((label, f"{label}: the id \"{model.id}\" is used twice; this file is ignored."))
            continue
        models[model.id] = model


def load(user_folder: Optional[Path] = None, *, repo: str = "Qwen/Qwen-Image-2.1", min_free_gb: Optional[float] = None, shipped_folder: Optional[Path] = None) -> Registry:
    """The registry: Qwen-Image-2.1 (from `repo`, which is the STUDIO_MODEL setting), then the shipped manifests, then those in `user_folder`."""
    models: dict[str, ImageModel] = {DEFAULT_ID: builtin_default(repo, min_free_gb)}
    problems: list[tuple[str, str]] = []
    _read_folder(SHIPPED_DIR if shipped_folder is None else shipped_folder, "shipped", models, problems)
    _read_folder(user_folder, "yours", models, problems)
    return Registry(models=models, problems=tuple(problems))


@lru_cache(maxsize=16)
def load_cached(folder: str, repo: str, min_free_gb: Optional[float]) -> Registry:
    """`load`, read once per (folder, repository, memory setting) and kept: a request must not read the disk, and a manifest dropped into the folder is found when the studio starts or when
    the person presses Look again (`forget`), not half-way through a run."""
    return load(Path(folder), repo=repo, min_free_gb=min_free_gb)


def forget() -> None:
    """Read the folders again the next time the registry is asked for (the Images tab's Look again; tests that write a manifest into a folder they have already asked about)."""
    load_cached.cache_clear()
