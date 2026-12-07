"""More than one image model (DESIGN.md §52, 1.32): the registry of manifests, the limits each model brings to a request, and a run of another model through the fake worker.

What these tests protect, in the order of the file:

1. The studio's own model (Qwen-Image 2.1) is the registry's first entry and is built from the constants `presets.py` always had, so a run that names no model is checked and made as before.
2. A manifest is checked when the studio starts, in words that name the file and the field: a typo in a person's own file is told on the page, and never takes the Images tab down.
3. Adding a model is adding a file: a manifest dropped into the person's folder is offered after Look again, with no change to the studio.
4. A request is held to the limits of the model it names: Z-Image's grid is 16 pixels and Qwen's is 32, so a size that is right for one is wrong for the other.
5. A run of another model gets its own worker (the key `image:<id>:`), never two models in memory, and its pictures say whose they are.
6. What the worker is started with: the profile of the model as JSON, and a folder of libraries when the manifest asks for one.
7. The generic pipeline refuses, before any weights load, a manifest that asks for an argument the installed diffusers' pipeline does not take.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from conftest import create_run, make_settings, open_result, wait_for, wait_for_worker_state

from studio import imagemodels as IM
from studio import presets as P
from studio.pipelines.base import ImageJob, PipelineError
from studio.pipelines.diffusers_image import DiffusersImagePipeline, signature_problem
from studio.runspec import RunCreate, RunRequestError, resolve_run
from studio.worker_client import WorkerClient, worker_env

SHIPPED = sorted(IM.SHIPPED_DIR.glob("*.json"))


def a_manifest(**changes: Any) -> dict[str, Any]:
    """A manifest that is valid, the shape a person would write by hand; a test changes one thing about it and sees what the studio says."""
    data: dict[str, Any] = {
        "id": "tiny-model", "name": "Tiny model", "repo": "someone/tiny-model", "pipeline": "TinyPipeline", "licence": "Free for you.",
        "sizes": {"multiple": 16, "min": 256, "max": 1024, "max_megapixels": 1.1, "aspect_ratios": {"1:1": [1024, 1024], "16:9": [1024, 576]}},
        "steps": {"min": 4, "max": 50, "default": 20},
        "guidance": {"param": "guidance_scale", "min": 1, "max": 10, "default": 4},
    }
    data.update(changes)
    return data


def write(folder: Path, name: str, data: Any) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def problems_of(body: dict[str, Any], tmp_path: Path, **overrides: Any) -> dict[tuple, str]:
    """Where each problem of a request is, and what is said of it (the form shows each beside its control)."""
    with pytest.raises(RunRequestError) as caught:
        resolve_run(RunCreate.model_validate(body), make_settings(tmp_path, **overrides))
    return {tuple(error[0]): error[1] for error in caught.value.errors}


def generate(model: str | None = None, **options: Any) -> dict[str, Any]:
    return {"mode": "generate", "prompt": "a lighthouse at dusk", "options": {**({"image_model": model} if model else {}), **options}}


# ---------------------------------------------------------------------------------------------------------------- 1. the studio's own model
def test_the_studios_own_model_is_built_from_the_constants_it_always_had():
    """If any of these drifted, a run that names no model would be held to other limits than before 1.32."""
    own = IM.load().info(None)
    assert own.id == IM.DEFAULT_ID and own.is_default and own.adapter == "qwen" and own.source == "built-in"
    assert own.aspect_ratios == dict(P.ASPECT_RATIOS) and own.default_aspect == P.DEFAULT_ASPECT and own.default_size == P.DEFAULT_SIZE
    assert (own.size_min, own.size_max, own.size_multiple, own.max_pixels) == (P.SIZE_MIN, P.SIZE_MAX, P.SIZE_MULTIPLE, P.MAX_PIXELS)
    assert own.steps == (P.STEPS_MIN, P.STEPS_MAX, P.DEFAULT_STEPS)
    assert own.guidance is not None and own.guidance[:3] == ("true_cfg_scale", P.CFG_MIN, P.CFG_MAX)
    assert own.edit and own.transparent and own.negative_prompt


def test_the_studios_own_model_comes_first_and_is_the_default_whoever_else_is_there(tmp_path):
    registry = IM.load(tmp_path / "mine")
    assert registry.ids()[0] == IM.DEFAULT_ID
    assert registry.info("") is registry.info(None) is registry.models[IM.DEFAULT_ID]


def test_the_studios_own_model_takes_its_repository_and_memory_check_from_the_settings():
    own = IM.load(repo="/models/my-qwen", min_free_gb=30).info(None)
    assert own.repo == "/models/my-qwen" and own.min_free_gb == 30


def test_nobody_can_redefine_the_studios_own_model_with_a_file(tmp_path):
    write(tmp_path, "qwen.json", a_manifest(id=IM.DEFAULT_ID))
    registry = IM.load(tmp_path)
    assert registry.models[IM.DEFAULT_ID].source == "built-in"  # the real one is untouched
    assert len(registry.problems) == 1 and "cannot be redefined" in registry.problems[0][1]


def test_an_unknown_model_is_refused_by_name_and_with_the_ones_there_are():
    with pytest.raises(IM.UnknownImageModel) as caught:
        IM.load().info("flux-9")
    assert "'flux-9'" in str(caught.value) and IM.DEFAULT_ID in str(caught.value) and "z-image" in str(caught.value)


# ---------------------------------------------------------------------------------------------------------------- the manifests the studio ships
def test_the_studio_ships_z_image_and_ernie_image():
    assert [path.stem for path in SHIPPED] == ["ernie-image", "z-image"]


@pytest.mark.parametrize("path", SHIPPED, ids=lambda path: path.stem)
def test_each_shipped_manifest_is_valid_and_its_sizes_are_on_its_grid(path):
    """A shipped manifest that does not parse would show up on every person's page as a problem; and a shape that is off the model's grid would make the pipeline quietly draw
    another size than the one asked for (the file name is the id, so that the folder and the registry agree)."""
    model = IM.parse_manifest(json.loads(path.read_text(encoding="utf-8")), source="shipped", file=path.name)
    assert model.id == path.stem and model.adapter == "diffusers" and not model.edit and not model.transparent
    for shape, (width, height) in model.aspect_ratios.items():
        assert width % model.size_multiple == 0 and height % model.size_multiple == 0, shape
        assert width * height <= model.max_pixels and model.size_min <= min(width, height) and max(width, height) <= model.size_max, shape
        assert abs(width / height - int(shape.split(":")[0]) / int(shape.split(":")[1])) < 0.08, f"{shape} is {width}x{height}: not the shape it says"
    assert model.default_aspect in model.aspect_ratios and model.steps[0] <= model.steps[2] <= model.steps[1]
    assert model.licence and model.licence_url.startswith("https://huggingface.co/") and model.size_gb > 0


def test_every_shipped_model_loads_with_no_problem():
    registry = IM.load()
    assert registry.problems == () and set(registry.ids()) == {IM.DEFAULT_ID, "z-image", "ernie-image"}


def test_z_image_and_ernie_image_are_what_their_cards_say():
    """The numbers of the two manifests are the model cards' (read on 2026-12-07); a different number is a decision that needs the card to say so."""
    z, ernie = IM.load().info("z-image"), IM.load().info("ernie-image")
    assert (z.repo, z.pipeline_class, z.licence.split(":")[1].strip().startswith("Apache-2.0")) == ("Tongyi-MAI/Z-Image", "ZImagePipeline", True)
    assert z.size_multiple == 16 and z.steps[2] == 40 and z.guidance == ("guidance_scale", 0.0, 10.0, 4.0) and z.negative_prompt
    assert z.call == {"cfg_normalization": False}
    assert (ernie.repo, ernie.pipeline_class, ernie.steps[2], ernie.guidance[3]) == ("Baidu/ERNIE-Image", "ErnieImagePipeline", 50, 4.0)
    assert sorted(ernie.aspect_ratios.values()) == sorted([(1024, 1024), (1200, 896), (896, 1200), (1264, 848), (848, 1264), (1376, 768), (768, 1376)])  # the card's seven sizes
    assert ernie.call == {"use_pe": False}  # the studio's Prompt builder does the enhancer's job


# ---------------------------------------------------------------------------------------------------------------- 2. a manifest is checked, in words
def parse(**changes: Any) -> IM.ImageModel:
    return IM.parse_manifest(a_manifest(**changes), source="yours", file="mine.json")


def test_a_valid_manifest_by_hand_becomes_a_model():
    model = parse()
    assert (model.id, model.name, model.size_multiple, model.max_pixels, model.default_aspect) == ("tiny-model", "Tiny model", 16, 1_100_000, "16:9")
    assert model.guidance == ("guidance_scale", 1.0, 10.0, 4.0) and model.steps == (4, 50, 20) and not model.negative_prompt and model.call == {} and model.dtype == "bfloat16"


def sizes(**changes: Any) -> dict[str, Any]:
    out = copy.deepcopy(a_manifest()["sizes"])
    out.update(changes)
    return out


BAD_MANIFESTS = [
    ("an id with capitals", {"id": "Tiny"}, "\"id\" must be lower-case"),
    ("an id that is too short", {"id": "t"}, "\"id\" must be lower-case"),
    ("no name", {"name": ""}, "\"name\" and \"repo\" must not be empty"),
    ("a pipeline that is not a class name", {"pipeline": "os.system"}, "\"pipeline\" must be the name of a diffusers class"),
    ("a dtype nobody has", {"dtype": "int4"}, "\"dtype\" must be one of"),
    ("no licence sentence", {"licence": "  "}, "\"licence\" must say"),
    ("a licence that is not text", {"licence": 3}, "\"licence\" must be text"),
    ("a negative size", {"size_gb": -1}, "cannot be negative"),
    ("a grid that is not a power of two", {"sizes": sizes(multiple=24)}, "sizes \"multiple\""),
    ("a smallest size above the largest", {"sizes": sizes(min=2048)}, "sizes need 64 <= min < max"),
    ("megapixels that are absurd", {"sizes": sizes(max_megapixels=500)}, "\"max_megapixels\" must be between"),
    ("a shape that is not a ratio", {"sizes": sizes(aspect_ratios={"wide": [1024, 576]})}, "must look like \"16:9\""),
    ("a size that is not two numbers", {"sizes": sizes(aspect_ratios={"1:1": [1024]})}, "list of two whole numbers"),
    ("a size off the grid", {"sizes": sizes(aspect_ratios={"1:1": [1000, 1000]})}, "not a multiple of 16"),
    ("a size beyond the model's largest", {"sizes": sizes(aspect_ratios={"1:1": [2048, 2048]})}, "is outside 256 to 1024"),
    ("a size beyond the megapixels", {"sizes": sizes(max_megapixels=0.5)}, "more than the \"max_megapixels\""),
    ("no shapes at all", {"sizes": sizes(aspect_ratios={})}, "at least one shape"),
    ("a default shape that is not there", {"sizes": sizes(default_aspect="4:3")}, "\"default_aspect\" '4:3' is not one of the shapes"),
    ("steps out of order", {"steps": {"min": 30, "max": 50, "default": 20}}, "steps need 1 <= min <= default <= max"),
    ("steps that are true", {"steps": {"min": True, "max": 50, "default": 20}}, "\"min\" must be a whole number"),
    ("guidance that names the prompt", {"guidance": {"param": "prompt", "min": 1, "max": 10, "default": 4}}, "must be the name of the pipeline's guidance argument"),
    ("guidance out of order", {"guidance": {"param": "guidance_scale", "min": 5, "max": 10, "default": 4}}, "guidance needs 0 <= min <= default <= max"),
    ("a model that says it edits", {"edit": True}, "text only"),
    ("a model that says it makes see-through pictures", {"transparent": True}, "text only"),
    ("a call that sets the prompt", {"call": {"prompt": "x"}}, "cannot set 'prompt'"),
    ("a call that sets the guidance again", {"call": {"guidance_scale": 7}}, "cannot set 'guidance_scale'"),
    ("a call argument that is a list", {"call": {"extra": [1]}}, "must be text, a number or true/false"),
    ("libs that climb out of their folder", {"libs": "../../etc"}, "\"libs\" must be the name of a folder"),
    ("gated that is a word", {"gated": "yes"}, "\"gated\" must be true or false"),
]


@pytest.mark.parametrize("why, changes, words", BAD_MANIFESTS, ids=[case[0] for case in BAD_MANIFESTS])
def test_a_manifest_that_cannot_be_used_says_which_file_and_which_field(why, changes, words):
    with pytest.raises(IM.ManifestError) as caught:
        parse(**changes)
    assert str(caught.value).startswith("mine.json: ") and words in str(caught.value), str(caught.value)


@pytest.mark.parametrize("missing", ["id", "name", "repo", "pipeline", "licence", "sizes", "steps"])
def test_a_manifest_that_leaves_out_a_required_field_names_it(missing):
    data = a_manifest()
    del data[missing]
    with pytest.raises(IM.ManifestError) as caught:
        IM.parse_manifest(data, source="yours", file="mine.json")
    assert f'"{missing}" is missing' in str(caught.value)


def test_a_manifest_must_be_one_object():
    with pytest.raises(IM.ManifestError, match="one JSON object"):
        IM.parse_manifest(["not", "an", "object"], source="yours", file="mine.json")


def test_a_model_without_guidance_has_none_and_a_manifest_may_say_so_with_null():
    assert parse(guidance=None).guidance is None
    data = a_manifest()
    del data["guidance"]
    assert IM.parse_manifest(data, source="yours", file="x.json").guidance is None


def test_a_fixed_call_argument_of_any_plain_kind_is_kept():
    assert parse(call={"use_pe": False, "style": "photo", "strength": 0.5, "n": 2}).call == {"use_pe": False, "style": "photo", "strength": 0.5, "n": 2}


# ---------------------------------------------------------------------------------------------------------------- 3. adding a model is adding a file
def test_a_manifest_in_the_persons_folder_adds_a_model(tmp_path):
    write(tmp_path / "mine", "tiny.json", a_manifest())
    registry = IM.load(tmp_path / "mine")
    assert registry.problems == () and registry.info("tiny-model").source == "yours" and registry.info("tiny-model").file == "yours/tiny.json"


def test_a_file_of_the_person_may_replace_a_shipped_model_of_the_same_id(tmp_path):
    """So that someone can tune Z-Image's sizes or steps without changing the studio: their file wins, and says so in `source`."""
    write(tmp_path, "z.json", a_manifest(id="z-image", name="My Z-Image"))
    registry = IM.load(tmp_path)
    assert registry.info("z-image").name == "My Z-Image" and registry.info("z-image").source == "yours" and registry.problems == ()


def test_two_files_of_the_person_with_one_id_keep_the_first_and_tell_of_the_second(tmp_path):
    write(tmp_path, "a.json", a_manifest(name="First"))
    write(tmp_path, "b.json", a_manifest(name="Second"))
    registry = IM.load(tmp_path)
    assert registry.info("tiny-model").name == "First"  # (files are read in name order, so the outcome never depends on the disk)
    assert len(registry.problems) == 1 and registry.problems[0][0] == "yours/b.json" and "used twice" in registry.problems[0][1]


def test_one_broken_file_is_a_problem_and_the_others_are_still_read(tmp_path):
    write(tmp_path, "a-broken.json", "{ this is not json")
    write(tmp_path, "b-wrong.json", a_manifest(id="wrong", steps={"min": 9, "max": 3, "default": 5}))
    write(tmp_path, "c-good.json", a_manifest(id="good-one"))
    (tmp_path / "notes.txt").write_text("not a manifest")  # (only .json files are read)
    registry = IM.load(tmp_path)
    assert "good-one" in registry.ids() and "wrong" not in registry.ids()
    assert [file for file, _ in registry.problems] == ["yours/a-broken.json", "yours/b-wrong.json"]
    assert "could not be read as JSON" in registry.problems[0][1] and "steps need" in registry.problems[1][1]


def test_a_folder_that_is_not_there_is_not_an_error(tmp_path):
    assert IM.load(tmp_path / "nowhere").problems == ()


def test_a_profile_survives_the_trip_to_a_worker_as_json():
    """The server tells a worker its model as JSON on the command line; every pair and triple comes back a list and must be a tuple again, and a field this release does not know is ignored."""
    for model in IM.load().models.values():
        sent = json.loads(json.dumps(model.to_dict()))
        sent["a_field_of_a_newer_release"] = 1
        assert IM.ImageModel.from_dict(sent) == model


def test_the_registry_is_read_once_and_again_after_look_again(tmp_path):
    folder = tmp_path / "mine"
    IM.forget()
    assert IM.load_cached(str(folder), "x/y", None).ids() == (IM.DEFAULT_ID, "ernie-image", "z-image")
    write(folder, "tiny.json", a_manifest())
    assert "tiny-model" not in IM.load_cached(str(folder), "x/y", None).ids()  # (a request does not read the disk)
    IM.forget()
    assert "tiny-model" in IM.load_cached(str(folder), "x/y", None).ids()


# ---------------------------------------------------------------------------------------------------------------- 4. a request is held to the limits of its model
def resolved(tmp_path, body, **overrides):
    return resolve_run(RunCreate.model_validate(body), make_settings(tmp_path, **overrides))


def test_a_run_that_names_no_model_is_the_studios_own_and_its_record_is_what_it_was(tmp_path):
    run = resolved(tmp_path, generate())
    assert (run.width, run.height, run.steps, run.image_model) == (*P.DEFAULT_SIZE, P.DEFAULT_STEPS, "")
    assert "image_model" not in run.options_snapshot()  # a record of a Qwen-Image run is byte for byte what it was before 1.32
    assert resolved(tmp_path, generate(IM.DEFAULT_ID)).image_model == "" and "image_model" not in resolved(tmp_path, generate(IM.DEFAULT_ID)).options_snapshot()


def test_a_run_of_another_model_gets_that_models_size_and_steps_when_it_names_none(tmp_path):
    run = resolved(tmp_path, generate("ernie-image"))
    assert (run.width, run.height, run.steps, run.image_model) == (1376, 768, 50, "ernie-image")  # ERNIE's 16:9 and its 50 steps, not Qwen's 2752x1536 and 40
    assert run.options_snapshot()["image_model"] == "ernie-image"
    assert resolved(tmp_path, generate("z-image")).steps == 40 and (resolved(tmp_path, generate("z-image")).width, resolved(tmp_path, generate("z-image")).height) == (2048, 1152)


def test_steps_the_request_names_win_even_when_they_equal_qwens(tmp_path):
    assert resolved(tmp_path, generate("ernie-image", steps=40)).steps == 40  # (it is "sent", so it is not replaced by the model's 50)


def test_a_size_is_held_to_the_grid_of_the_model_it_is_for(tmp_path):
    """1008 is a multiple of 16 (Z-Image's grid) and not of 32 (Qwen's): the same request is right for one model and wrong for the other."""
    assert resolved(tmp_path, generate("z-image", width=1008, height=1008)).width == 1008
    assert problems_of(generate(None, width=1008, height=1008), tmp_path)[("options", "width")] == "Must be a multiple of 32."
    assert problems_of(generate("z-image", width=1000, height=1008), tmp_path)[("options", "width")] == "Must be a multiple of 16."


def test_a_size_is_held_to_the_range_and_the_megapixels_of_the_model(tmp_path):
    assert problems_of(generate("z-image", width=256, height=1024), tmp_path)[("options", "width")] == "Must be between 512 and 2560 pixels."
    assert problems_of(generate("ernie-image", width=1536, height=1024), tmp_path)[("options", "width")] == "Must be between 512 and 1376 pixels."
    assert "the limit is 4.2 MP" in problems_of(generate("z-image", width=2560, height=2560), tmp_path)[("options", "width")]
    assert resolved(tmp_path, generate("z-image", width=2560, height=1536)).height == 1536  # 3.9 MP, inside it


def test_steps_are_held_to_the_range_of_the_model(tmp_path):
    assert problems_of(generate("z-image", steps=5), tmp_path)[("options", "steps")] == "Must be between 10 and 100."
    assert problems_of(generate("ernie-image", steps=7), tmp_path)[("options", "steps")] == "Must be between 8 and 100."
    assert resolved(tmp_path, generate(None, steps=5)).steps == 5  # Qwen's own range starts at 1


def test_guidance_is_held_to_the_range_of_the_model(tmp_path):
    assert problems_of(generate("ernie-image", cfg_scale=0.5), tmp_path)[("options", "cfg_scale")] == "Must be between 1 and 10."
    assert resolved(tmp_path, generate("ernie-image", cfg_scale=7.5)).cfg_scale == 7.5


def test_a_full_size_is_held_to_the_limits_of_the_model_too(tmp_path):
    body = generate("z-image", width=1024, height=1024, steps=20, draft=False, full={"width": 3000, "height": 3000, "steps": 20})
    found = problems_of(body, tmp_path)
    assert found[("options", "full", "width")] == "Must be between 512 and 2560 pixels."
    ok = resolved(tmp_path, generate("z-image", width=1024, height=1024, steps=20, full={"width": 2048, "height": 2048, "steps": 40}))
    assert ok.full.width == 2048


def test_an_unknown_model_is_a_problem_beside_the_control_and_the_rest_is_still_checked(tmp_path):
    found = problems_of(generate("flux-9", steps=0), tmp_path)
    assert "There is no image model 'flux-9'" in found[("options", "image_model")]
    assert ("options", "steps") in found  # (every problem at once)


def test_other_models_make_pictures_from_text_so_edit_and_see_through_are_refused_in_words(tmp_path):
    edit = {"mode": "edit", "prompt": "make it night", "options": {"image_model": "z-image"}, "input_images": [{"upload_id": "0" * 32}]}
    assert "Z-Image makes pictures from text only: Edit, local edits and masks work with Qwen-Image 2.1." in problems_of(edit, tmp_path)[("options", "image_model")]
    assert "see-through background is made by Qwen-Image 2.1 only" in problems_of(generate("z-image", transparent=True), tmp_path)[("options", "transparent")]


def test_a_model_without_a_negative_prompt_or_guidance_says_so(tmp_path):
    write(tmp_path / "data" / "image-models", "bare.json", a_manifest(id="bare", guidance=None))
    found = problems_of(generate("bare", negative_prompt="blur", cfg_scale=3.0), tmp_path)
    assert found[("options", "negative_prompt")] == "Tiny model does not take a negative prompt."
    assert found[("options", "cfg_scale")] == "Tiny model has no guidance setting."
    assert resolved(tmp_path, generate("bare", negative_prompt="  ")).negative_prompt is None  # a blank one is no negative prompt, as everywhere


@pytest.mark.parametrize("mode, extra, said", [("music", {"duration": 30}, "Not used for music."), ("vector", {}, "Not used for Vector."), ("video", {}, "Only used for Generate.")])
def test_the_other_kinds_of_run_refuse_an_image_model(tmp_path, mode, extra, said):
    """A Music, Vector or Video run that names an image model is a mistake the form should hear about, in each mode's own words, and not a model silently ignored."""
    body = {"mode": mode, "prompt": "something", "options": {"image_model": "z-image", **extra}}
    assert problems_of(body, tmp_path)[("options", "image_model")] == said


# ---------------------------------------------------------------------------------------------------------------- 5. a run of another model, through the fake worker
def models_of(client) -> dict[str, dict]:
    return {model["id"]: model for model in client.get("/api/capabilities").json()["image_models"]["models"]}


def alive_models(client) -> set[str]:
    return {key for key, c in client.app.state.jobs._clients.items() if c.alive()}


def wait_for_checks(client, timeout: float = 20.0) -> None:
    """The start-up checks run in the background; a model is `available` once its own has passed."""
    import time

    deadline = time.monotonic() + timeout
    while any(model["state"] in ("pending", "running") for model in models_of(client).values()):
        assert time.monotonic() < deadline, models_of(client)
        time.sleep(0.05)


def test_capabilities_list_every_model_with_its_limits_and_the_studios_own_first(client):
    wait_for_checks(client)
    listing = client.get("/api/capabilities").json()["image_models"]
    assert listing["default"] == IM.DEFAULT_ID and listing["problems"] == []
    assert [m["id"] for m in listing["models"]] == [IM.DEFAULT_ID, "ernie-image", "z-image"]
    own, z = listing["models"][0], models_of(client)["z-image"]
    assert own["default"] and own["edit"] and own["transparent"] and own["size"]["multiple"] == 32 and own["steps"]["default"] == 40 and own["model"] == "fake-pipeline"
    assert not z["default"] and not z["edit"] and not z["transparent"] and z["size"] == {"min": 512, "max": 2560, "multiple": 16, "max_pixels": 4_200_000}
    assert z["steps"] == {"min": 10, "max": 100, "default": 40} and z["guidance"] == {"min": 0.0, "max": 10.0, "default": 4.0} and z["negative_prompt"]
    assert z["aspect_ratios"]["16:9"] == [2048, 1152] and z["default_aspect"] == "16:9" and z["available"] and z["state"] == "done" and z["model"] == "fake-z-image"
    assert z["licence"] and z["licence_url"] and z["size_gb"] > 0 and not z["gated"] and z["source"] == "shipped"


def test_the_capabilities_that_describe_the_studios_own_model_are_still_about_it(client):
    """`aspect_ratios`, `defaults` and `limits.size` are the studio's own model's, so a page from before 1.32 works as it did."""
    caps = client.get("/api/capabilities").json()
    assert caps["aspect_ratios"]["16:9"] == [2752, 1536] and caps["limits"]["size"]["multiple"] == 32 and caps["defaults"]["steps"] == 40 and caps["model"] == "fake-pipeline"


def test_a_run_of_another_model_is_made_by_that_models_worker_and_the_picture_says_whose(client):
    run = wait_for(client, create_run(client, image_model="z-image", width=512, height=512, steps=10)["id"])
    assert run["status"] == "done" and run["model_id"] == "fake-z-image" and run["options"]["image_model"] == "z-image"
    status = client.get("/api/status").json()["worker"]
    assert status["model"] == "image" and status["engine"] == "z-image"
    picture = open_result(client, run)
    assert picture.size == (512, 512) and picture.text["model"] == "fake-z-image"  # the worker wrote whose picture it is into the file


def test_the_studios_own_model_is_unchanged_in_the_record_and_the_worker(client):
    run = wait_for(client, create_run(client)["id"])
    assert run["model_id"] == "fake-pipeline" and "image_model" not in run["options"]
    assert client.get("/api/status").json()["worker"]["engine"] is None and alive_models(client) == {"image"}


def test_two_image_models_are_never_in_memory_together(client_factory):
    """Qwen, then Z-Image, then ERNIE-Image, then Qwen again: each run replaces the model in memory (decision #41), and a run that follows another of the same model reuses its worker."""
    client = client_factory(fake_step_delay_ms=1)
    first = wait_for(client, create_run(client)["id"])
    assert alive_models(client) == {"image"}
    wait_for(client, create_run(client, image_model="z-image", width=512, height=512, steps=10)["id"])
    assert alive_models(client) == {"image:z-image:"}
    pid = client.get("/api/status").json()["worker"]["pid"]
    wait_for(client, create_run(client, image_model="z-image", width=512, height=512, steps=10)["id"])
    assert client.get("/api/status").json()["worker"]["pid"] == pid  # the same worker, not a new one
    wait_for(client, create_run(client, image_model="ernie-image", width=768, height=768, steps=8)["id"])
    assert alive_models(client) == {"image:ernie-image:"}
    again = wait_for(client, create_run(client)["id"])
    assert alive_models(client) == {"image"} and first["status"] == again["status"] == "done"


def test_the_pill_names_the_other_model_while_it_is_the_one_in_memory(client):
    wait_for(client, create_run(client, image_model="ernie-image", width=768, height=768, steps=8)["id"])
    worker = client.get("/api/status").json()["worker"]
    assert (worker["model"], worker["engine"], worker["state"]) == ("image", "ernie-image", "ready")


def test_load_model_can_name_an_image_model_and_unload_takes_it_out(client):
    assert client.post("/api/model/load", json={"model": "image", "engine": "z-image"}).status_code == 202
    ready = wait_for_worker_state(client, "ready")["worker"]
    assert ready["model"] == "image" and ready["engine"] == "z-image"
    assert client.post("/api/model/load", json={"model": "image", "engine": "z-image"}).status_code == 200  # already there: nothing to do
    assert client.post("/api/model/unload", json={"model": "image"}).status_code == 200
    assert wait_for_worker_state(client, "unloaded")["worker"]["model"] is None


def test_load_model_refuses_an_image_model_that_is_not_there(client):
    response = client.post("/api/model/load", json={"model": "image", "engine": "flux-9"})
    assert response.status_code == 422 and "There is no image model 'flux-9'" in response.text


def test_a_run_of_another_model_is_refused_over_the_api_with_the_models_words(client):
    response = client.post("/api/runs", json=generate("z-image", width=1000, height=1008, steps=10))
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "options", "width"] and "multiple of 16" in response.json()["detail"][0]["msg"]


def test_the_fake_pipeline_of_another_model_cannot_edit_and_says_so(tmp_path):
    from studio.pipelines.fake import FakePipeline

    pipeline = FakePipeline(step_delay_ms=0, model=IM.load().info("z-image"))
    assert pipeline.load()["supports"] == {"negative_prompt": True, "cfg_scale": True, "step_progress": True, "transparent": False, "edit": False, "resolution": False}
    job = ImageJob(run_id="0" * 32, mode="edit", prompt="x", negative_prompt=None, width=None, height=None, steps=3, cfg_scale=None, seeds=[1])
    with pytest.raises(PipelineError, match="makes pictures from text only"):
        pipeline.generate(job, 0, 1, lambda step, total: None)


def test_a_model_the_person_added_is_offered_run_and_drawn_with_no_change_to_the_studio(client_factory, tmp_path):
    write(tmp_path / "mine", "tiny.json", a_manifest())
    client = client_factory(image_models_dir=tmp_path / "mine")
    wait_for_checks(client)
    assert models_of(client)["tiny-model"]["source"] == "yours" and models_of(client)["tiny-model"]["available"]
    run = wait_for(client, create_run(client, image_model="tiny-model", width=256, height=256, steps=4)["id"])
    assert run["status"] == "done" and run["model_id"] == "fake-tiny-model" and open_result(client, run).text["model"] == "fake-tiny-model"


def test_look_again_finds_a_manifest_dropped_in_after_the_start(client_factory, tmp_path):
    client = client_factory(image_models_dir=tmp_path / "mine")
    wait_for_checks(client)
    assert "tiny-model" not in models_of(client)
    write(tmp_path / "mine", "tiny.json", a_manifest())
    assert "tiny-model" not in models_of(client)  # (nothing reads the disk behind the person's back)
    response = client.post("/api/image-models/recheck")
    assert response.status_code == 200 and "tiny-model" in [m["id"] for m in response.json()["models"]]
    assert models_of(client)["tiny-model"]["available"]


def test_a_manifest_with_a_typo_is_told_on_the_page_and_the_other_models_still_work(client_factory, tmp_path):
    write(tmp_path / "mine", "oops.json", a_manifest(id="oops", steps={"min": 50, "max": 4, "default": 20}))
    client = client_factory(image_models_dir=tmp_path / "mine")
    wait_for_checks(client)
    listing = client.get("/api/capabilities").json()["image_models"]
    assert [p["file"] for p in listing["problems"]] == ["yours/oops.json"] and "steps need" in listing["problems"][0]["message"]
    assert "oops" not in models_of(client) and wait_for(client, create_run(client)["id"])["status"] == "done"


def test_the_queue_orders_runs_by_the_model_each_needs(client_factory):
    """Grouping puts the runs of one model together (§47.7): a Z-Image run between two Qwen runs is a model change, and grouping removes it."""
    client = client_factory(fake_step_delay_ms=20)
    jobs = client.app.state.jobs
    ids = [create_run(client, steps=3)["id"], create_run(client, image_model="z-image", width=512, height=512, steps=10)["id"], create_run(client, steps=3)["id"]]
    keys = [jobs._kind_of(jobs.db.get_run(run_id)) for run_id in ids]
    assert keys == ["image", "image:z-image:", "image"]
    for run_id in ids:
        wait_for(client, run_id)


# ---------------------------------------------------------------------------------------------------------------- 6. what the worker is started with
def test_the_studios_own_worker_is_started_as_it_always_was(tmp_path):
    command = WorkerClient(make_settings(tmp_path), lambda event: None, "image").command()
    assert "--engine" not in command and "--engine-config" not in command and command[command.index("--model") + 1] == "Qwen/Qwen-Image-2.1"


def test_another_models_worker_is_started_with_its_repository_and_its_profile(tmp_path):
    settings = make_settings(tmp_path)
    command = WorkerClient(settings, lambda event: None, "image", "z-image").command()
    assert command[command.index("--model") + 1] == "Tongyi-MAI/Z-Image" and command[command.index("--engine") + 1] == "z-image" and command[command.index("--kind") + 1] == "image"
    assert IM.ImageModel.from_dict(json.loads(command[command.index("--engine-config") + 1])) == settings.image_registry().info("z-image")


def test_a_start_up_check_of_another_model_runs_the_same_command_with_probe(tmp_path):
    command = WorkerClient(make_settings(tmp_path), lambda event: None, "image", "ernie-image").command(probe=True)
    assert command[-1] == "--probe" and command[command.index("--engine") + 1] == "ernie-image"


def test_a_model_with_its_own_diffusers_has_that_folder_first_on_its_workers_path(tmp_path):
    write(tmp_path / "data" / "image-models", "newer.json", a_manifest(id="newer", libs="diffusers-0.43"))
    settings = make_settings(tmp_path, image_libs=tmp_path / "libs")
    assert worker_env(settings, "image", "newer")["PYTHONPATH"].split(":")[0] == str(tmp_path / "libs" / "diffusers-0.43")
    assert str(tmp_path / "libs") not in worker_env(settings, "image", "z-image")["PYTHONPATH"]  # a model that names none keeps the image worker's own
    assert str(tmp_path / "libs") not in worker_env(settings, "image")["PYTHONPATH"]
    assert str(tmp_path / "libs") not in worker_env(make_settings(tmp_path), "image", "newer")["PYTHONPATH"]  # no STUDIO_IMAGE_LIBS: nothing to put there


def test_the_settings_read_the_two_new_variables_from_the_environment(tmp_path):
    from studio.config import Settings

    settings = Settings.from_env({"STUDIO_DATA_DIR": str(tmp_path), "STUDIO_IMAGE_MODELS_DIR": str(tmp_path / "mine"), "STUDIO_IMAGE_LIBS": str(tmp_path / "libs")})
    assert settings.image_models_folder == tmp_path / "mine" and settings.image_libs == tmp_path / "libs"
    plain = Settings.from_env({"STUDIO_DATA_DIR": str(tmp_path)})
    assert plain.image_models_folder == tmp_path / "image-models" and plain.image_libs is None


# ---------------------------------------------------------------------------------------------------------------- 7. the generic pipeline checks the call before it loads anything
class Takes:
    """A stand-in for a diffusers pipeline class, with the signature a test gives it."""

    @staticmethod
    def make(*names: str, var_keyword: bool = False) -> type:
        args = ", ".join(f"{name}=None" for name in names) + (", **kwargs" if var_keyword else "")
        namespace: dict[str, Any] = {}
        exec(f"def __call__(self, {args}): pass", namespace)  # noqa: S102 (builds a signature for the test, from names the test wrote)
        return type("StandIn", (), {"__call__": namespace["__call__"]})


BASE_ARGUMENTS = ("prompt", "height", "width", "num_inference_steps", "generator")


def test_a_manifest_that_fits_the_pipelines_call_has_no_problem():
    z = IM.load().info("z-image")
    assert signature_problem(z, Takes.make(*BASE_ARGUMENTS, "guidance_scale", "negative_prompt", "cfg_normalization")) is None


def test_an_argument_the_pipeline_does_not_take_is_named_with_the_manifest_that_asked_for_it():
    ernie = IM.load().info("ernie-image")
    said = signature_problem(ernie, Takes.make(*BASE_ARGUMENTS, "guidance_scale", "negative_prompt"))  # (an older diffusers: no `use_pe`)
    assert said is not None and "'use_pe'" in said and "ErnieImagePipeline" in said and "ERNIE-Image" in said and "ernie-image.json" in said
    assert "'negative_prompt'" not in said and "'guidance_scale'" not in said  # only what is missing


def test_every_missing_argument_is_named_at_once():
    said = signature_problem(IM.load().info("z-image"), Takes.make("prompt", "height"))
    assert said is not None and all(f"'{name}'" in said for name in ("width", "num_inference_steps", "generator", "guidance_scale", "negative_prompt", "cfg_normalization"))


def test_a_pipeline_that_takes_any_keyword_is_believed():
    assert signature_problem(IM.load().info("ernie-image"), Takes.make("prompt", var_keyword=True)) is None


def test_a_model_without_guidance_or_a_negative_prompt_needs_neither_argument():
    model = IM.parse_manifest(a_manifest(guidance=None), source="yours", file="x.json")
    assert signature_problem(model, Takes.make(*BASE_ARGUMENTS)) is None


class FakeTorch:
    """The little of torch the call needs: a generator that remembers the seed it was given."""

    class Generator:
        def __init__(self, device: str):
            self.device, self.seed = device, None

        def manual_seed(self, seed: int):
            self.seed = seed
            return self


def loaded(model_id: str, supports: dict[str, bool] | None = None) -> DiffusersImagePipeline:
    pipeline = DiffusersImagePipeline(IM.load().info(model_id))
    pipeline._torch = FakeTorch
    pipeline._supports = supports if supports is not None else {"step_progress": True}
    return pipeline


def job(**changes: Any) -> ImageJob:
    values: dict[str, Any] = dict(run_id="0" * 32, mode="generate", prompt="a lighthouse", negative_prompt=None, width=2048, height=1152, steps=30, cfg_scale=None, seeds=[7])
    values.update(changes)
    return ImageJob(**values)


def test_the_call_has_the_prompt_the_size_the_steps_the_seed_and_the_models_usual_guidance():
    kwargs = loaded("z-image").call_arguments(job(), 7, lambda step, total: None)
    assert (kwargs["prompt"], kwargs["width"], kwargs["height"], kwargs["num_inference_steps"]) == ("a lighthouse", 2048, 1152, 30)
    assert kwargs["generator"].seed == 7 and kwargs["generator"].device == "cuda"
    assert kwargs["guidance_scale"] == 4.0 and kwargs["cfg_normalization"] is False  # the manifest's usual guidance, and its fixed argument
    assert "negative_prompt" not in kwargs and callable(kwargs["callback_on_step_end"])


def test_a_guidance_and_a_negative_prompt_in_the_job_are_what_the_call_gets():
    kwargs = loaded("z-image").call_arguments(job(cfg_scale=5.5, negative_prompt="blur"), 1, lambda step, total: None)
    assert kwargs["guidance_scale"] == 5.5 and kwargs["negative_prompt"] == "blur"


def test_the_guidance_goes_under_the_name_the_manifest_gives_it():
    model = IM.parse_manifest(a_manifest(guidance={"param": "true_cfg_scale", "min": 1, "max": 9, "default": 2}), source="yours", file="x.json")
    pipeline = DiffusersImagePipeline(model)
    pipeline._torch, pipeline._supports = FakeTorch, {}
    kwargs = pipeline.call_arguments(job(), 1, lambda step, total: None)
    assert kwargs["true_cfg_scale"] == 2.0 and "guidance_scale" not in kwargs and "callback_on_step_end" not in kwargs  # (no progress callback for a class that reports none)


def test_the_progress_callback_reports_one_based_steps_and_hands_the_pipelines_arguments_back():
    seen: list[tuple[int, int]] = []
    kwargs = loaded("ernie-image").call_arguments(job(steps=8), 1, lambda step, total: seen.append((step, total)))
    handed = {"latents": object()}
    assert kwargs["callback_on_step_end"](None, 0, 999, handed) is handed
    kwargs["callback_on_step_end"](None, 7, 1, handed)
    kwargs["callback_on_step_end"](None, 99, 1, handed)  # (a pipeline that counts past its steps is held at the last)
    assert seen == [(1, 8), (8, 8), (8, 8)]


def test_the_models_own_fixed_argument_reaches_the_call():
    assert loaded("ernie-image").call_arguments(job(), 1, lambda step, total: None)["use_pe"] is False


def test_the_generic_pipeline_refuses_an_edit_and_a_model_that_is_not_loaded():
    with pytest.raises(PipelineError, match="not loaded"):
        DiffusersImagePipeline(IM.load().info("z-image")).generate(job(), 0, 1, lambda step, total: None)
    pipeline = loaded("z-image")
    pipeline._pipe = object()
    with pytest.raises(PipelineError, match="makes pictures from text only"):
        pipeline.generate(job(mode="edit"), 0, 1, lambda step, total: None)
