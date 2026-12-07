"""Request models for creating a run, and their resolution into a fully specified run.

Pydantic checks the *shape* of the request (types, no unknown fields). `resolve_run`
then applies the limits from DESIGN.md §6 and the server configuration, and reports
every problem with its field location so the UI can show it next to the control.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, replace
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from . import imagemodels
from . import looks as looks_mod
from . import presets as P
from . import seeds as seeds_mod
from . import vector as V
from . import musicmodels as music_models
from .config import Settings
from .docstore import DocStore, valid_id
from .localedit import EDGE_CAP, FEATHER_DEFAULT, GROW_DEFAULT, words_with_hint
from .video import registry as video_registry
from .video.options import ONLY_FOR_VIDEO, VideoSpec, check_video

_ID = re.compile(r"^[0-9a-f]{32}$")


class FullSize(BaseModel):
    """What a run that was made smaller than intended should be at full size (DESIGN.md §23.1). The page records it
    so Regenerate larger works from the history; the server checks it and keeps it, and uses it for nothing else."""

    model_config = ConfigDict(extra="forbid", strict=True)

    width: int
    height: int
    steps: int


class LocalEditOptions(BaseModel):
    """A local edit (DESIGN.md §48): only the region marked in the mask changes. `base` is the 1-based place of the picture that is edited among the edit's images (the mask is another of
    them, with the role `mask`); `grow` is how many pixels beyond the marked line the model's drawing is kept, and `feather` how many more it takes to fade to the original (§48.3)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    base: int = Field(ge=1)
    grow: int = Field(default=GROW_DEFAULT, ge=0, le=EDGE_CAP)  # the most a request may say; a picture's own limit (`localedit.edge_limit`: 64, or more on a big TIFF) is checked when the run is queued
    feather: int = Field(default=FEATHER_DEFAULT, ge=0, le=EDGE_CAP)


class RunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    width: Optional[int] = None
    height: Optional[int] = None
    steps: int = P.DEFAULT_STEPS
    seed: Optional[int] = None  # None = pick a random seed on the server
    num_images: int = 1
    negative_prompt: Optional[str] = None
    cfg_scale: Optional[float] = None
    transparent: bool = False
    resolution: Optional[int] = None  # Edit only: 1024 or 2048, sizes every input and the result (DESIGN.md §21.4)
    shape_from: Optional[int] = None  # Edit only: 1-based number of the image the result's shape follows (Size on Auto)
    local_edit: Optional[LocalEditOptions] = None  # Edit only: change only the region the mask input marks (DESIGN.md §48)
    image_model: Optional[str] = None  # Generate only: which image model (`imagemodels`); absent = the studio's own, Qwen-Image 2.1 (DESIGN.md §52)
    look_id: Optional[str] = None  # Generate and Edit: a saved look whose words are added to the prompt (DESIGN.md §53); the run records which
    # Generate, Edit, Music and Vector: how the run's pictures, tracks or drawings get their seeds (DESIGN.md §57). None or true = the spread rule of 1.32 (the first has the seed asked for, the
    # others seeds far from it and from each other); false = the older rule, `seed`, `seed + 1`, ... which the page asks for only when it repeats a run made before 1.32 exactly (Retry,
    # Regenerate larger). Not for Video: a clip has one seed.
    seed_spread: Optional[bool] = None
    draft: bool = False  # a small, quick try of the prompt (DESIGN.md §22.2): limited by the server, runs ahead of the queue
    full: Optional[FullSize] = None  # Generate only: the size and steps this run stands in for (DESIGN.md §23.1)
    duration: Optional[int] = None  # Music only: the most seconds of music to make; the model may stop sooner (DESIGN.md §26.3)
    tracks: Optional[int] = None  # Music only: how many versions of the same description
    music_model: Optional[str] = None  # Music only: which music model (`musicmodels.ids()`); absent = the studio's default (DESIGN.md §51)
    fields: Optional[dict[str, str]] = None  # Music only: what the page's fields said, kept for Reuse and never interpreted
    # Vector only (DESIGN.md §31.12.5). Each is None when not sent, and the server then uses the default of §31.12.2 (`steps`, `seed` and `num_images`
    # are the ones every mode has: the steps and the seed of the drawing, and the number of versions). The text ones are plain strings and not Literals
    # so that `vector.check_options` can refuse a wrong one in its own words, the same ones the page shows.
    colours: Optional[int] = None
    palette: Optional[list[str]] = None
    kind: Optional[str] = None
    width_mm: Optional[float] = None
    height_mm: Optional[float] = None
    layers_by: Optional[str] = None
    arrangement: Optional[str] = None
    stack_order: Optional[str] = None
    bleed_mm: Optional[float] = None
    min_feature_mm: Optional[float] = None
    kerf_mm: Optional[float] = None
    thin_lines: Optional[str] = None  # `thicken` (the default) or `drop`: what happens to a stroke narrower than the smallest feature (DESIGN.md §41.3)
    recipe: Optional[str] = None  # the page's edited text for what the studio sends; None means the server builds it (`vector.build_recipe`)
    # Video only (DESIGN.md §46.10). Each is None when not sent, and the server then uses the default; the text ones are plain strings and not Literals so that `video.options.check_video`
    # can refuse a wrong one in its own words. `width`, `height` and `seed` are the ones every mode has (the clip's size, and its seed).
    mode: Optional[str] = None  # `text` or `image`: Text to video, or Image to video (which needs a start picture); None = image if a picture was sent, else text
    quality: Optional[str] = None  # `draft` (the distilled model)
    seconds: Optional[float] = None  # the length; the server works out the frames (8n + 1)
    frames: Optional[int] = None  # or the frames themselves, which must already be 8n + 1 (not together with seconds)
    fps: Optional[int] = None
    sound: Optional[str] = None  # "what you hear": dialogue, ambience, music, joined to the prompt for the model
    keep_sound: Optional[bool] = None  # false takes the sound out of the saved file (it does not make the clip cheaper)
    segments: Optional[int] = None  # a clip made in one pass: 1
    strength: Optional[float] = None  # how firmly the start picture is held to (1.0 as tried on the Spark)


class InputRef(BaseModel):
    """One image of an edit: an upload that is waiting (`upload_id`), or an image from an earlier run
    (`image_id`, a result or an input). `role` is display-only for now (DESIGN.md §21.5)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    upload_id: Optional[str] = None
    image_id: Optional[str] = None
    role: Literal["reference", "marked", "mask"] = "reference"


class PromptRef(BaseModel):
    """Which saved prompt, and which of its versions, a run is made from (DESIGN.md §37.3 rule 3, §37.4). The server checks that they exist when the run is queued."""

    model_config = ConfigDict(extra="forbid", strict=True)

    prompt_id: str = Field(pattern=_ID.pattern)
    version: int = Field(ge=1)


class VariationOf(BaseModel):
    """Which run, and which of its pictures, a run was made from with More like this (DESIGN.md §43.3, §43.6). `how` is `seeds` (more takes of the same words, with
    new seeds) or `picture` (an edit of the picked picture); `image_id` is the picture that was on the screen, or None when the button was on a card. The server checks that
    the run and the picture exist when the run is queued, and keeps the link."""

    model_config = ConfigDict(extra="forbid", strict=True)

    run_id: str = Field(pattern=_ID.pattern)
    image_id: Optional[str] = Field(default=None, pattern=_ID.pattern)
    how: Literal["seeds", "picture"]


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["generate", "edit", "music", "vector", "video"] = "generate"
    prompt: str
    options: RunOptions = Field(default_factory=RunOptions)
    input_images: Optional[list[InputRef]] = None  # Edit only, in the order the model sees them
    lyrics: Optional[str] = None  # Music only: absent, empty or blank means instrumental (DESIGN.md §26.1)
    prompt_ref: Optional[PromptRef] = None  # all kinds: the saved prompt this run is made from (§37.4)
    variation_of: Optional[VariationOf] = None  # Generate and Edit only: the run this one is More like this of (§43.6)


class RunRequestError(Exception):
    """One or more fields failed validation. Rendered like FastAPI's own 422 errors."""

    def __init__(self, errors: list[tuple[Any, ...]]):
        super().__init__("; ".join(error[1] for error in errors))
        self.errors = errors

    def detail(self) -> list[dict[str, Any]]:
        """Each error as FastAPI's own are shaped: where, the words, and a type. A video error may carry a third item, its code (`bad_size`, `bad_frames`, `too_long`, ...), which becomes
        the type; every other error is a `value_error`."""
        return [{"loc": ["body", *error[0]], "msg": error[1], "type": error[2] if len(error) > 2 else "value_error"} for error in self.errors]


@dataclass(frozen=True)
class ResolvedRun:
    mode: str
    prompt: str  # as typed by the user (used for filenames and display)
    effective_prompt: str  # what the model receives (e.g. with the RGBA wrapper)
    negative_prompt: Optional[str]
    width: Optional[int]  # None = let the pipeline size the result (Edit mode)
    height: Optional[int]
    steps: int
    seed: int
    seed_was_random: bool
    num_images: int
    cfg_scale: Optional[float]
    transparent: bool
    inputs: tuple[InputRef, ...] = ()
    resolution: Optional[int] = None  # Edit: 1024 or 2048 (default 1024); None in Generate
    shape_from: Optional[int] = None  # Edit with Size on Auto: the image the result follows, if one was chosen
    draft: bool = False
    full: Optional[FullSize] = None
    local_edit: Optional[LocalEditOptions] = None  # Edit: only the region the mask marks changes (§48); `effective_prompt` then has the hint for the model
    look: Optional[dict[str, str]] = None  # Generate and Edit: the look the run was made in, `{"id", "name"}` (DESIGN.md §53); its words are already in `effective_prompt`
    image_model: str = ""  # Generate: the id of the image model when it is not the studio's own, "" for Qwen-Image 2.1 (§52): every run made before 1.32, and every run that names none, is ""
    seed_spread: bool = False  # Generate, Edit, Music and Vector: the seeds of the pictures, tracks or drawings follow the spread rule (§57); False for a Video run, which has one seed
    lyrics: Optional[str] = None  # Music: what the user wrote, None for an instrumental track
    duration: Optional[int] = None  # Music: seconds, an upper bound
    fields: Optional[dict[str, str]] = None  # Music: the page's fields, for Reuse
    music_model: Optional[str] = None  # Music: the model's id (`musicmodels`), always filled in
    # Vector: what the clean-up is asked for. For a vector run `prompt` is the user's idea, `effective_prompt` the recipe sent to the model,
    # `negative_prompt` the fixed negative, `width` and `height` the drawing's pixel size and `cfg_scale` the guidance (§31.12.6).
    vector: Optional[V.VectorOptions] = None
    prompt_ref: Optional[PromptRef] = None  # the saved prompt and version this run is made from (§37.4); checked and recorded when it is queued
    variation_of: Optional[VariationOf] = None  # the run this one is More like this of (§43.6); checked and recorded when it is queued
    video: Optional[VideoSpec] = None  # Video: the clip as asked for, every default filled in (§46.9); `prompt` is what happens, `effective_prompt` what the model is sent

    @property
    def instrumental(self) -> bool:
        return self.mode == "music" and self.lyrics is None

    @property
    def seeds(self) -> list[int]:
        """The seed of each picture, by the rule this run was made with (`seeds.py`, DESIGN.md §57). `jobs.py` builds the worker's list from the stored record by the same function."""
        return seeds_mod.seeds_for(self.seed, self.num_images, spread=self.seed_spread)

    def options_snapshot(self) -> dict[str, Any]:
        """Exactly what the run used; Reuse and Retry restore from this."""
        if self.mode == "vector":
            # the fixture's `run.options` (tests/vector_contract.json): the clean-up's options, the drawing's, and the words that were sent
            options = self.vector
            assert options is not None  # a vector run always has them
            return {
                "colours": options.colours,
                "palette": list(options.palette),
                "kind": options.kind,
                "width_mm": options.width_mm,
                "height_mm": options.height_mm,
                "layers_by": options.layers_by,
                "arrangement": options.arrangement,
                "stack_order": options.stack_order,
                "bleed_mm": options.bleed_mm,
                "min_feature_mm": options.min_feature_mm,
                "kerf_mm": options.kerf_mm,
                "thin_lines": options.thin_lines,
                "steps": self.steps,
                "seed": self.seed,
                "num_images": self.num_images,
                "recipe": self.effective_prompt,  # what was sent, whether the page edited it or the server built it
                "seed_was_random": self.seed_was_random,
                "seed_spread": self.seed_spread,  # which rule gave the drawings their seeds (§57): a run made before 1.32 has no such record, and is read as False
                "negative": self.negative_prompt,
                "draw_width": self.width,
                "draw_height": self.height,
            }
        if self.mode == "video":
            assert self.video is not None  # a video run always has it
            return self.video.options_snapshot()
        if self.mode == "music":
            return {
                "duration": self.duration,
                "steps": self.steps,
                "seed": self.seed,
                "seed_was_random": self.seed_was_random,
                "seed_spread": self.seed_spread,  # which rule gave the versions their seeds (§57): a run made before 1.32 has no such record, and is read as False
                "tracks": self.num_images,
                "instrumental": self.instrumental,
                "fields": self.fields or {},
                "music_model": self.music_model,
            }
        return {
            "width": self.width,
            "height": self.height,
            "steps": self.steps,
            "seed": self.seed,
            "seed_was_random": self.seed_was_random,
            "seed_spread": self.seed_spread,  # which rule gave the pictures their seeds (§57): a run made before 1.32 has no such record, and is read as False
            "num_images": self.num_images,
            "negative_prompt": self.negative_prompt,
            "cfg_scale": self.cfg_scale,
            "transparent": self.transparent,
            "resolution": self.resolution,
            "shape_from": self.shape_from,
            "roles": [ref.role for ref in self.inputs],
            "draft": self.draft,
            "full": self.full.model_dump() if self.full else None,
            **({"local_edit": self.local_edit.model_dump()} if self.local_edit else {}),  # only a local edit has it (§48.4): every other run's record is what it always was
            **({"image_model": self.image_model} if self.image_model else {}),  # only a run of another model has it (§52.5): a Qwen-Image 2.1 run's record is what it always was
            **({"look": self.look} if self.look else {}),  # only a run made in a look has it (§53.4)
        }


# The options that mean something only for a Vector run: sending one with another kind of run is a mistake the page should hear about, as it is for
# the music options in `resolve_run`.
_ONLY_FOR_VECTOR = ("colours", "palette", "kind", "width_mm", "height_mm", "layers_by", "arrangement", "stack_order", "bleed_mm", "min_feature_mm", "kerf_mm", "thin_lines", "recipe")


def _video_only_errors(sent: set[str]) -> list[tuple[tuple[Any, ...], str]]:
    """The 422 field errors for any Video-only option that was sent with a run that is not a Video run."""
    return [(("options", name), "Only used for Video.") for name in ONLY_FOR_VIDEO if name in sent]


def _vector_only_errors(sent: set[str]) -> list[tuple[tuple[Any, ...], str]]:
    """The 422 field errors for any Vector-only option that was sent with a run that is not a Vector run."""
    return [(("options", name), "Only used for Vector.") for name in _ONLY_FOR_VECTOR if name in sent]


_MUSIC_FIELD_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
# Options that mean something for a picture and nothing for a track: sending one is a mistake the page should hear about.
_NOT_FOR_MUSIC = ("width", "height", "num_images", "negative_prompt", "cfg_scale", "transparent", "resolution", "shape_from", "local_edit",
                  "draft", "full", "image_model", "look_id")


def _resolve_music(req: RunCreate, settings: Settings) -> ResolvedRun:
    """A music run (DESIGN.md §26.3): the description, optional lyrics, and a few limits. Instrumental when the lyrics
    are absent or blank."""
    errors: list[tuple[tuple[Any, ...], str]] = []
    opts = req.options
    sent = opts.model_fields_set

    description = req.prompt.strip()
    if not description:
        errors.append((("prompt",), "Describe the music."))
    elif len(description) > P.MUSIC_DESCRIPTION_MAX:
        errors.append((("prompt",), f"The description is {len(description)} characters; the limit is {P.MUSIC_DESCRIPTION_MAX}."))

    try:  # the model decides what is allowed: its length, its steps, and whether it can sing at all (DESIGN.md §51.2)
        model = music_models.info(opts.music_model or settings.music_default)
    except music_models.UnknownMusicModel as exc:
        errors.append((("options", "music_model"), str(exc)))
        model = music_models.info(settings.music_default)  # (so that the rest is checked too, and all the problems are told at once)

    lyrics = (req.lyrics or "").strip() or None
    if lyrics is not None and len(lyrics) > P.MUSIC_LYRICS_MAX:
        errors.append((("lyrics",), f"The lyrics are {len(lyrics)} characters; the limit is {P.MUSIC_LYRICS_MAX}."))
    if lyrics is not None and not model.lyrics:
        singers = ", ".join(other.name for other in music_models.MODELS if other.lyrics)
        errors.append((("lyrics",), f"{model.name} makes instrumental music only. Take the lyrics off, or choose a model that sings ({singers})."))

    longest = music_models.max_seconds_for(model, settings.music_max_seconds)
    duration = opts.duration if opts.duration is not None else min(P.MUSIC_DEFAULT_SECONDS, longest)
    if not P.MUSIC_DURATION_MIN <= duration <= longest:
        errors.append((("options", "duration"), f"Must be between {P.MUSIC_DURATION_MIN} and {longest} seconds for {model.name}."))

    tracks = opts.tracks if opts.tracks is not None else 1
    if not 1 <= tracks <= settings.music_max_tracks:
        errors.append((("options", "tracks"), f"Must be between 1 and {settings.music_max_tracks}."))

    fewest, most, usual = model.steps
    steps = opts.steps if "steps" in sent else usual
    if not fewest <= steps <= most:
        errors.append((("options", "steps"), f"Must be between {fewest} and {most} for {model.name}."))

    if opts.seed is not None and not 0 <= opts.seed <= P.SEED_MAX:
        errors.append((("options", "seed"), f"Must be between 0 and {P.SEED_MAX}."))

    fields = opts.fields
    if fields is not None:
        if len(fields) > P.MUSIC_FIELDS_MAX:
            errors.append((("options", "fields"), f"At most {P.MUSIC_FIELDS_MAX} fields."))
        for key, value in fields.items():
            if not _MUSIC_FIELD_KEY.match(key):
                errors.append((("options", "fields", key), "A field name is lowercase letters, digits and underscores."))
            elif len(value) > P.MUSIC_FIELD_MAX:
                errors.append((("options", "fields", key), f"At most {P.MUSIC_FIELD_MAX} characters."))

    for name in _NOT_FOR_MUSIC:
        if name in sent:
            errors.append((("options", name), "Not used for music."))
    errors.extend(_vector_only_errors(sent))
    errors.extend(_video_only_errors(sent))
    if req.input_images:
        errors.append((("input_images",), "Images are only used in Edit mode."))
    if errors:
        raise RunRequestError(errors)

    seed_was_random = opts.seed is None
    seed = secrets.randbelow(P.SEED_MAX - settings.music_max_tracks + 2) if seed_was_random else opts.seed
    return ResolvedRun(
        mode="music", prompt=description, effective_prompt=description, negative_prompt=None, width=None, height=None,
        steps=steps, seed=seed, seed_was_random=seed_was_random, num_images=tracks, cfg_scale=None, transparent=False,
        lyrics=lyrics, duration=duration, fields=dict(fields) if fields else None, music_model=model.id,
        seed_spread=opts.seed_spread is not False,  # asked for or not mentioned: the spread rule; only an exact repeat of an older run says False (§57)
    )


# Options that mean something for a picture or a track and nothing for a Vector run (DESIGN.md §31.12.5): its size is in millimetres, its guidance and
# negative text are the studio's own, and the rest belong to Generate, Edit and Music.
_NOT_FOR_VECTOR = ("width", "height", "negative_prompt", "cfg_scale", "transparent", "resolution", "shape_from", "local_edit", "draft", "full", "duration", "tracks",
                   "fields", "image_model", "look_id")


def _built_recipe(idea: str, options: V.VectorOptions, *, check_length: bool) -> V.Recipe:
    """The recipe the studio builds for an idea (`vector.build_recipe`). One that is longer than an edit of it may be (`RECIPE_MAX_CHARS`) is refused,
    when `check_length` is true: it would be stored as the run's recipe, and Reuse would then send it back as an edit that is too long. (When the page
    sent its own edit, the built text is not used and its length is no concern.)"""
    built = V.build_recipe(idea, options.kind, options.colours, options.palette)
    if check_length and len(built.positive) > V.RECIPE_MAX_CHARS:
        raise RunRequestError([(("prompt",), f"The prompt is too long: with the words the studio adds it makes {len(built.positive)} characters, "
                                             f"and the limit is {V.RECIPE_MAX_CHARS}.")])
    return built


class RecipeRequest(BaseModel):
    """The body of `POST /api/vector/recipe` (DESIGN.md §31.12.7): the few things the words the studio adds depend on. Each but the idea is optional,
    with the same defaults as a run."""

    model_config = ConfigDict(extra="forbid", strict=True)

    prompt: str
    kind: Optional[str] = None
    colours: Optional[int] = None
    palette: Optional[list[str]] = None


def resolve_recipe(req: RecipeRequest, settings: Settings) -> V.Recipe:
    """The recipe for the form to show: what a run with these choices would send. Pure text, no model and no database. The fields are checked as a
    run checks them (so the page hears the same words), and so is the length. Raises `RunRequestError` (a `422`)."""
    errors: list[tuple[tuple[Any, ...], str]] = []
    idea = req.prompt.strip()
    if not idea:
        errors.append((("prompt",), "Describe what to draw."))
    elif len(idea) > settings.max_prompt_chars:
        errors.append((("prompt",), f"The prompt is {len(idea)} characters; the limit is {settings.max_prompt_chars}."))
    chosen = V.VectorOptions(
        colours=req.colours if req.colours is not None else V.COLOURS_DEFAULT, palette=tuple(req.palette or ()),
        kind=req.kind if req.kind is not None else V.KIND_DEFAULT)  # type: ignore[arg-type]
    # the options this body does not carry are the defaults, which are always fine, so any problem found here is with one of the three it does
    errors.extend(((name,), message) for name, message in V.check_options(chosen))
    if errors:
        raise RunRequestError(errors)
    return _built_recipe(idea, chosen, check_length=True)


def _resolve_vector(req: RunCreate, settings: Settings) -> ResolvedRun:
    """A Vector run (DESIGN.md §31.12.5): an idea, the clean-up's options (checked by the engine's own `vector.check_options`, so the wording is the
    same wherever it is shown), and the words the studio adds to the idea (`vector.build_recipe`, unless the page sent its edited text)."""
    errors: list[tuple[tuple[Any, ...], str]] = []
    opts = req.options
    sent = opts.model_fields_set

    idea = req.prompt.strip()
    if not idea:
        errors.append((("prompt",), "Describe what to draw."))
    elif len(idea) > settings.max_prompt_chars:
        errors.append((("prompt",), f"The prompt is {len(idea)} characters; the limit is {settings.max_prompt_chars}."))

    # the clean-up's options: what was sent, else the default. `shape_layer_cap` and `fill_mode` are not on the form (§31.12.9 item 7), so they stay
    # at the engine's defaults.
    chosen = V.VectorOptions(
        colours=opts.colours if opts.colours is not None else V.COLOURS_DEFAULT,
        palette=tuple(opts.palette or ()),
        kind=opts.kind if opts.kind is not None else V.KIND_DEFAULT,  # type: ignore[arg-type]
        width_mm=opts.width_mm if opts.width_mm is not None else V.SIZE_MM_DEFAULT,
        height_mm=opts.height_mm if opts.height_mm is not None else V.SIZE_MM_DEFAULT,
        layers_by=opts.layers_by if opts.layers_by is not None else V.LAYERS_BY_DEFAULT,  # type: ignore[arg-type]
        arrangement=opts.arrangement if opts.arrangement is not None else V.ARRANGEMENT_DEFAULT,  # type: ignore[arg-type]
        stack_order=opts.stack_order if opts.stack_order is not None else V.STACK_ORDER_DEFAULT,  # type: ignore[arg-type]
        bleed_mm=opts.bleed_mm if opts.bleed_mm is not None else V.BLEED_MM_DEFAULT,
        min_feature_mm=opts.min_feature_mm if opts.min_feature_mm is not None else V.MIN_FEATURE_MM_DEFAULT,
        kerf_mm=opts.kerf_mm if opts.kerf_mm is not None else V.KERF_MM_DEFAULT,
        thin_lines=opts.thin_lines if opts.thin_lines is not None else V.THIN_LINES_REQUEST_DEFAULT,  # type: ignore[arg-type]
    )
    errors.extend((("options", name), message) for name, message in V.check_options(chosen))

    if not P.STEPS_MIN <= opts.steps <= P.STEPS_MAX:
        errors.append((("options", "steps"), f"Must be between {P.STEPS_MIN} and {P.STEPS_MAX}."))
    # the number of versions has its own limit (1 to 4), not the picture limit of STUDIO_MAX_IMAGES_PER_RUN
    if not V.VERSIONS_MIN <= opts.num_images <= V.VERSIONS_MAX:
        errors.append((("options", "num_images"), f"Must be between {V.VERSIONS_MIN} and {V.VERSIONS_MAX}."))
    if opts.seed is not None and not 0 <= opts.seed <= P.SEED_MAX:
        errors.append((("options", "seed"), f"Must be between 0 and {P.SEED_MAX}."))

    # a blank edited recipe is the same as none, as a blank negative prompt or blank lyrics are for the other modes: the server builds it
    edited = (opts.recipe or "").strip() or None
    if edited is not None and len(edited) > V.RECIPE_MAX_CHARS:
        errors.append((("options", "recipe"), f"The recipe is {len(edited)} characters; the limit is {V.RECIPE_MAX_CHARS}."))

    for name in _NOT_FOR_VECTOR:
        if name in sent:
            errors.append((("options", name), "Not used for Vector."))
    errors.extend(_video_only_errors(sent))
    if req.lyrics is not None:
        errors.append((("lyrics",), "Lyrics are only used for music."))
    if req.input_images:
        errors.append((("input_images",), "Images are only used in Edit mode."))
    if errors:
        raise RunRequestError(errors)

    # The words sent to the model. The negative text is always the studio's; the positive one is the page's edit, or built from the idea (and then
    # checked, as `_built_recipe` says)
    built = _built_recipe(idea, chosen, check_length=edited is None)
    positive = edited if edited is not None else built.positive

    draw_width, draw_height = V.draw_size(chosen.width_mm, chosen.height_mm)
    seed_was_random = opts.seed is None
    seed = secrets.randbelow(P.SEED_MAX - opts.num_images + 2) if seed_was_random else opts.seed  # room for seed + n - 1 under the limit
    return ResolvedRun(
        mode="vector", prompt=idea, effective_prompt=positive, negative_prompt=built.negative, width=draw_width, height=draw_height,
        steps=opts.steps, seed=seed, seed_was_random=seed_was_random, num_images=opts.num_images, cfg_scale=V.RECIPE_CFG_SCALE, transparent=False,
        vector=chosen, seed_spread=opts.seed_spread is not False,  # (§57, as for pictures)
    )


def _local_edit_errors(local: LocalEditOptions, refs: tuple[InputRef, ...], transparent: bool) -> list[tuple[tuple[Any, ...], str]]:
    """What is wrong with a local edit's request, without looking at a picture (DESIGN.md §48.4): exactly one mask among the images, a picture to edit that is not the mask, and no
    transparent result (the mask and the picture's own transparency would both say what is clear). What the mask SAYS (its shape, whether anything is marked) is checked when the run
    is queued, where the pictures can be read."""
    errors: list[tuple[tuple[Any, ...], str]] = []
    masks = [i for i, ref in enumerate(refs) if ref.role == "mask"]
    if len(masks) != 1:
        errors.append((("input_images",), "A local edit needs exactly one mask among its images (the part to change, painted white)." if not masks
                       else f"A local edit takes one mask; this one has {len(masks)}."))
    if not 1 <= local.base <= len(refs):
        errors.append((("options", "local_edit", "base"), f"Must be between 1 and the number of images ({len(refs)})."))
    elif refs[local.base - 1].role == "mask":
        errors.append((("options", "local_edit", "base"), "The picture to edit can't be the mask."))
    if transparent:
        errors.append((("options", "local_edit"), "A local edit can't also ask for a transparent result."))
    return errors


def _variation_errors(req: RunCreate, settings: Settings) -> list[tuple[tuple[Any, ...], str]]:
    """What is wrong with the `variation_of` of a request, from the request alone (the run and the picture it names are looked up when it is queued, §43.6): it is only for
    pictures, so not for music or a drawing; and a variation made from a picture is an edit run, and is only allowed once it has been switched on (`STUDIO_VARIATIONS_FROM_PICTURE`)."""
    link = req.variation_of
    if link is None:
        return []
    if req.mode not in ("generate", "edit"):
        return [(("variation_of",), "Only used for pictures.")]
    if link.how == "picture":
        if not settings.variations_from_picture:
            return [(("variation_of", "how"), "Variations of a picture have not been switched on on this machine.")]
        if req.mode != "edit":
            return [(("variation_of", "how"), "A variation made from a picture is an edit of it: use the Edit mode and give the picture as the input.")]
    return []


def resolve_run(req: RunCreate, settings: Settings) -> ResolvedRun:
    errors = _variation_errors(req, settings)
    try:
        resolved = _resolve_run(req, settings)
    except RunRequestError as other:  # the request's other problems are told together with this one, so that the form can show them all at once
        raise RunRequestError([*errors, *other.errors]) from other
    if errors:
        raise RunRequestError(errors)
    if req.prompt_ref is not None:
        resolved = replace(resolved, prompt_ref=req.prompt_ref)
    if req.variation_of is not None:
        resolved = replace(resolved, variation_of=req.variation_of)
    return resolved


def _resolve_video(req: RunCreate, settings: Settings) -> ResolvedRun:
    """A video run (DESIGN.md §46.10): what happens, the options of a clip (checked by `video.options.check_video`, which is where the rules and the words of their errors are), and
    the start picture, if any, which is checked when the run is queued (the upload or image it names must exist). A run's `prompt` is what happens; what the model is sent is that
    joined with what you hear."""
    info = video_registry.info(video_registry.primary(settings.pipeline))
    spec, problems = check_video(prompt=req.prompt, sent=req.options.model_fields_set, opts=req.options, pictures=len(req.input_images or []), info=info,
                                 max_seconds=settings.video_max_seconds, max_prompt_chars=settings.max_prompt_chars)
    errors: list[tuple[Any, ...]] = list(problems)
    if req.lyrics is not None:
        errors.append((("lyrics",), "Lyrics are only used for music.", "value_error"))
    for name in ("image_model", "look_id"):
        if name in req.options.model_fields_set:
            errors.append((("options", name), "Only used for Generate.", "value_error"))
    if "seed_spread" in req.options.model_fields_set:
        errors.append((("options", "seed_spread"), "Not used for video: a clip has one seed.", "value_error"))
    if errors or spec is None:
        raise RunRequestError(errors)
    return ResolvedRun(
        mode="video", prompt=req.prompt.strip(), effective_prompt=spec.effective_prompt, negative_prompt=None, width=spec.width, height=spec.height, steps=8, seed=spec.seed,
        seed_was_random=spec.seed_was_random, num_images=1, cfg_scale=None, transparent=False, inputs=tuple(req.input_images or ()), video=spec,
    )


def _chosen_image_model(req: RunCreate, settings: Settings, errors: list[tuple[tuple[Any, ...], str]]) -> "imagemodels.ImageModel":
    """The image model a Generate or Edit run is made with (DESIGN.md §52.5): the one it names, else Qwen-Image 2.1. An unknown id, and anything the chosen model cannot do (Edit, a
    see-through background, a negative prompt it does not take, a guidance setting it does not have), is added to `errors` in words, so that the form shows it beside the control; the
    rest of the request is then checked against the studio's own model, so that every problem is told at once."""
    registry = settings.image_registry()
    opts = req.options
    try:
        model = registry.info(opts.image_model)
    except imagemodels.UnknownImageModel as exc:
        errors.append((("options", "image_model"), str(exc)))
        return registry.info(None)
    if model.is_default:
        return model
    where = ("options", "image_model")
    if req.mode != "generate":
        errors.append((where, f"{model.name} makes pictures from text only: Edit, local edits and masks work with {registry.info(None).name}."))
    if opts.transparent and not model.transparent:
        errors.append((("options", "transparent"), f"A picture with a see-through background is made by {registry.info(None).name} only."))
    if (opts.negative_prompt or "").strip() and not model.negative_prompt:
        errors.append((("options", "negative_prompt"), f"{model.name} does not take a negative prompt."))
    if opts.cfg_scale is not None and model.guidance is None:
        errors.append((("options", "cfg_scale"), f"{model.name} has no guidance setting."))
    return model


def _resolve_run(req: RunCreate, settings: Settings) -> ResolvedRun:
    if req.mode == "video":
        return _resolve_video(req, settings)
    if req.mode == "music":
        return _resolve_music(req, settings)
    if req.mode == "vector":
        return _resolve_vector(req, settings)
    errors: list[tuple[tuple[Any, ...], str]] = []
    opts = req.options
    sent = opts.model_fields_set
    model = _chosen_image_model(req, settings, errors)  # (the model decides the sizes, steps and guidance below: Qwen-Image 2.1 unless the run names another)
    errors.extend(_vector_only_errors(sent))
    errors.extend(_video_only_errors(sent))
    for name in ("duration", "tracks", "fields", "music_model"):
        if name in sent:
            errors.append((("options", name), "Only used for music."))
    if req.lyrics is not None:
        errors.append((("lyrics",), "Lyrics are only used for music."))

    prompt = req.prompt.strip()
    if not prompt:
        errors.append((("prompt",), "Enter a prompt."))
    elif len(prompt) > settings.max_prompt_chars:
        errors.append((("prompt",), f"The prompt is {len(prompt)} characters; the limit is {settings.max_prompt_chars}."))

    negative = (opts.negative_prompt or "").strip() or None
    if negative and len(negative) > settings.max_prompt_chars:
        errors.append((("options", "negative_prompt"), f"The negative prompt is longer than {settings.max_prompt_chars} characters."))

    look = None  # a saved look adds its words to the prompt (DESIGN.md §53): the prompt stays as typed, and what the model is sent is the two together
    if opts.look_id is not None:
        look = looks_mod.LookStore(DocStore(settings.data_dir / "looks")).get(opts.look_id) if valid_id(opts.look_id) else None
        if look is None:
            errors.append((("options", "look_id"), "That look is not there any more. Choose another, or none."))
    words = looks_mod.compose(prompt, look) if prompt else prompt
    if look is not None and prompt and len(words) > settings.max_prompt_chars:
        errors.append((("options", "look_id"), f"The prompt and the look together are {len(words)} characters; the limit is {settings.max_prompt_chars}."))

    width, height = opts.width, opts.height
    if (width is None) != (height is None):
        missing = "width" if width is None else "height"
        errors.append((("options", missing), "Width and height must be given together."))
    elif width is None:
        # No size at all. Generate gets the model's default size (Qwen-Image 2.1: 16:9, 2752x1536, DESIGN.md §34), so an API caller that names none
        # and the page's own default agree. An Edit stays None: the pipeline sizes it from the images (§21.4), and 1.16 keeps that.
        if req.mode == "generate":
            width, height = model.default_size
    else:
        size_ok = True
        for name, value in (("width", width), ("height", height)):
            if not model.size_min <= value <= model.size_max:
                errors.append((("options", name), f"Must be between {model.size_min} and {model.size_max} pixels."))
                size_ok = False
            elif value % model.size_multiple:
                errors.append((("options", name), f"Must be a multiple of {model.size_multiple}."))
                size_ok = False
        if size_ok and width * height > model.max_pixels:
            errors.append((
                ("options", "width"),
                f"{width}x{height} is {width * height / 1e6:.2f} MP; the limit is {model.max_pixels / 1e6:.1f} MP.",
            ))

    steps = opts.steps if "steps" in sent else model.steps[2]  # a request that names no steps gets the model's usual number, not Qwen's
    if not model.steps[0] <= steps <= model.steps[1]:
        errors.append((("options", "steps"), f"Must be between {model.steps[0]} and {model.steps[1]}."))
    if not 1 <= opts.num_images <= settings.max_images_per_run:
        errors.append((("options", "num_images"), f"Must be between 1 and {settings.max_images_per_run}."))
    if opts.seed is not None and not 0 <= opts.seed <= P.SEED_MAX:
        errors.append((("options", "seed"), f"Must be between 0 and {P.SEED_MAX}."))
    if opts.cfg_scale is not None and model.guidance is not None and not model.guidance[1] <= opts.cfg_scale <= model.guidance[2]:
        errors.append((("options", "cfg_scale"), f"Must be between {model.guidance[1]:g} and {model.guidance[2]:g}."))

    if opts.draft:  # small by rule, because it is allowed to jump the queue (DESIGN.md §22.2)
        if req.mode != "generate":
            errors.append((("options", "draft"), "Drafts are only for Generate."))
        elif opts.width is None or opts.height is None:
            errors.append((("options", "draft"), "A draft needs an explicit size."))
        else:
            if max(opts.width, opts.height) > settings.draft_size:
                errors.append((("options", "width"), f"A draft is at most {settings.draft_size} pixels on its long side."))
            if steps > settings.draft_steps:
                errors.append((("options", "steps"), f"A draft uses at most {settings.draft_steps} steps."))
            if opts.num_images != 1:
                errors.append((("options", "num_images"), "A draft makes one image."))

    if opts.full is not None:  # the bigger version this run stands in for (DESIGN.md §23.1)
        full = opts.full
        if req.mode != "generate":
            errors.append((("options", "full"), "A full size is only recorded for Generate."))
        else:
            full_ok = True
            for name, value in (("width", full.width), ("height", full.height)):
                if not model.size_min <= value <= model.size_max:
                    errors.append((("options", "full", name), f"Must be between {model.size_min} and {model.size_max} pixels."))
                    full_ok = False
                elif value % model.size_multiple:
                    errors.append((("options", "full", name), f"Must be a multiple of {model.size_multiple}."))
                    full_ok = False
            if full_ok and full.width * full.height > model.max_pixels:
                errors.append((
                    ("options", "full", "width"),
                    f"{full.width}x{full.height} is {full.width * full.height / 1e6:.2f} MP; the limit is {model.max_pixels / 1e6:.1f} MP.",
                ))
            if not model.steps[0] <= full.steps <= model.steps[1]:
                errors.append((("options", "full", "steps"), f"Must be between {model.steps[0]} and {model.steps[1]}."))
            if full_ok and width is not None and height is not None and not (
                full.width >= width and full.height >= height and (full.width, full.height) != (width, height)
            ):
                errors.append((("options", "full"), f"The full size must be larger than the run ({width}x{height}) and smaller in neither side."))

    refs = tuple(req.input_images or ())
    resolution: Optional[int] = None
    if req.mode == "generate":
        if refs:
            errors.append((("input_images",), "Images are only used in Edit mode."))
        if opts.resolution is not None:
            errors.append((("options", "resolution"), "Resolution is only used in Edit mode."))
        if opts.shape_from is not None:
            errors.append((("options", "shape_from"), "Following an image's shape is only used in Edit mode."))
        if opts.local_edit is not None:
            errors.append((("options", "local_edit"), "A local edit is only used in Edit mode."))
    else:
        cap = settings.max_input_images
        if not refs:
            errors.append((("input_images",), "Add at least one image to edit."))
        elif len(refs) > cap:
            errors.append((("input_images",), f"An edit takes at most {cap} images; this one has {len(refs)}."))
        for i, ref in enumerate(refs):
            given = [value for value in (ref.upload_id, ref.image_id) if value is not None]
            if len(given) != 1:
                errors.append((("input_images", i), f"Image {i + 1}: give either an upload_id or an image_id."))
            elif not _ID.match(given[0]):
                errors.append((("input_images", i), f"Image {i + 1}: that isn't a valid id."))
        if refs and all(ref.role == "mask" for ref in refs):
            errors.append((("input_images",), "At least one image must be a picture to edit, not only masks."))
        resolution = opts.resolution if opts.resolution is not None else P.DEFAULT_RESOLUTION
        if resolution not in P.RESOLUTIONS:
            errors.append((("options", "resolution"), f"Must be one of {', '.join(str(r) for r in P.RESOLUTIONS)}."))
        if opts.shape_from is not None:
            if width is not None:
                errors.append((("options", "shape_from"), "Following an image's shape only applies when Size is Auto."))
            elif not 1 <= opts.shape_from <= max(len(refs), 1):
                errors.append((("options", "shape_from"), f"Must be between 1 and the number of images ({len(refs)})."))
            elif refs and refs[opts.shape_from - 1].role == "mask":
                errors.append((("options", "shape_from"), "A mask can't set the result's shape; pick one of the pictures."))
        if opts.local_edit is not None:
            errors.extend(_local_edit_errors(opts.local_edit, refs, opts.transparent))

    if errors:
        raise RunRequestError(errors)

    seed_was_random = opts.seed is None
    seed = secrets.randbelow(P.SEED_MAX - settings.max_images_per_run + 2) if seed_was_random else opts.seed

    return ResolvedRun(
        mode=req.mode,
        prompt=prompt,
        effective_prompt=(P.apply_transparent_format(words) if opts.transparent else words_with_hint(words, settings.local_edit_hint) if opts.local_edit else words),
        negative_prompt=negative,
        width=width,
        height=height,
        steps=steps,
        seed=seed,
        seed_was_random=seed_was_random,
        num_images=opts.num_images,
        cfg_scale=opts.cfg_scale,
        transparent=opts.transparent,
        inputs=refs,
        resolution=resolution,
        shape_from=opts.shape_from,
        local_edit=opts.local_edit,
        draft=opts.draft,
        full=opts.full,
        image_model="" if model.is_default else model.id,
        look=None if look is None else {"id": look["id"], "name": look["name"]},
        seed_spread=opts.seed_spread is not False,  # asked for or not mentioned: the spread rule; only an exact repeat of an older run says False (§57)
    )
