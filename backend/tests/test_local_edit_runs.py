"""Local edits through the API with the fake pipeline (DESIGN.md §48, criteria 513 to 520): a run that changes only the region the mask marks.

The fake pipeline draws a picture that is different from the original in EVERY pixel, which is the worst a model can do, so these tests show that the part of the picture that was not
marked is the original's own pixels no matter what the model made there. What they protect, in a person's terms:
  - **only the marked region changes**: outside it (and its edge) the saved picture is the original byte for byte, the picture is the original's size, and inside it is the model's;
  - **the model is sent the picture with the region outlined, and never the mask**; the words it is sent say what the red line means, and the words the person typed are kept as they were;
  - **a request that cannot work is refused at once, in words, at the field** (no mask, two masks, a mask of another shape, nothing marked, a transparent result), and nothing is left behind.
"""

from __future__ import annotations

import io
import random

import pytest
from conftest import create_edit, create_run, edit_body, image_bytes, open_result, stage, wait_for
from PIL import Image, ImageDraw

from studio import localedit

SIZE = (192, 128)  # a 3:2 picture: the fake pipeline works at about 1 MP, so its answer is far larger than this and is scaled down to it


def noisy(size=SIZE, seed=1) -> bytes:
    """A picture in which no two neighbouring pixels are alike, so a pixel changed anywhere is found."""
    rng = random.Random(seed)
    image = Image.new("RGB", size)
    image.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(size[0] * size[1])])
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


REGION = (60, 40, 121, 91)  # the box the default mask marks, as a bounding box (the rectangle is drawn with its last pixel included)


def mask_png(box=(60, 40, 120, 90), size=SIZE) -> bytes:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rectangle(box, fill=255)
    out = io.BytesIO()
    mask.save(out, "PNG")
    return out.getvalue()


def refs(client, *, base=None, mask=None, extra=()):
    """The edit's images: the picture, any other pictures, then the mask (last, as the page puts it)."""
    base = stage(client, base or noisy())
    pictures = [{"upload_id": base["upload_id"]}, *({"upload_id": stage(client, data)["upload_id"]} for data in extra)]
    mask = stage(client, mask or mask_png())
    return [*pictures, {"upload_id": mask["upload_id"], "role": "mask"}]


def local_edit(client, prompt="make the sky green", expect=201, options=None, **refs_kwargs):
    given = refs(client, **refs_kwargs)
    options = {"local_edit": {"base": 1}, **(options or {})}
    return create_edit(client, prompt, given, expect=expect, **options)


def inside(inner, outer) -> bool:
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def grown_box(box, pixels, size=SIZE):
    return (max(0, box[0] - pixels), max(0, box[1] - pixels), min(size[0], box[2] + pixels), min(size[1], box[3] + pixels))


# ---------------------------------------------------------------- only the marked region changes
def test_only_the_marked_region_changes_and_every_other_pixel_is_the_originals_own(client):
    run = wait_for(client, local_edit(client)["id"])
    assert run["status"] == "done"
    original = Image.open(io.BytesIO(noisy())).convert("RGB")
    opened = open_result(client, run)
    result = opened.convert("RGB")
    assert result.size == SIZE  # the original's size, though the model worked at its own
    changed = localedit.changed_box(original, result)
    assert changed is not None  # the region is the model's
    assert inside(changed, grown_box(REGION, localedit.reach_of(localedit.GROW_DEFAULT, localedit.FEATHER_DEFAULT)))  # and nothing beyond the edge changed by one pixel
    assert result.getpixel((5, 5)) == original.getpixel((5, 5)) and result.getpixel((185, 120)) == original.getpixel((185, 120))
    assert result.getpixel((90, 65)) != original.getpixel((90, 65))  # the middle of the region is not the original
    assert opened.text["inputs"] == "1" and opened.text["local_edit"] == "grow=8 feather=12"  # the file still says what made it: one picture was sent (the outlined one), and how it was composed


def test_each_picture_of_a_run_of_several_is_put_back_through_the_mask(client):
    run = wait_for(client, local_edit(client, options={"num_images": 2})["id"])
    original = Image.open(io.BytesIO(noisy())).convert("RGB")
    assert len(run["images"]) == 2
    for index in range(2):
        result = open_result(client, run, index).convert("RGB")
        assert result.size == SIZE and inside(localedit.changed_box(original, result), grown_box(REGION, 40))


def test_the_edge_follows_the_grow_and_the_feather_that_were_asked_for(client):
    original = Image.open(io.BytesIO(noisy())).convert("RGB")
    hard = open_result(client, wait_for(client, local_edit(client, options={"local_edit": {"base": 1, "grow": 0, "feather": 0}})["id"])).convert("RGB")
    box = localedit.changed_box(original, hard)
    assert inside(box, REGION)  # with no edge the change is exactly the marked rectangle (or less, where the answer happens to match)
    soft = open_result(client, wait_for(client, local_edit(client, options={"local_edit": {"base": 1, "grow": 16, "feather": 24}})["id"])).convert("RGB")
    assert inside(localedit.changed_box(original, soft), grown_box(REGION, localedit.reach_of(16, 24)))
    assert not inside(localedit.changed_box(original, soft), REGION)  # and the grown edge does reach past the line


def test_the_grow_and_the_feather_asked_for_are_the_ones_the_answer_is_put_back_with(client, monkeypatch):
    seen = []
    real = localedit.compose_file

    def spy(original, mask, answer, grow, feather):
        seen.append((grow, feather))
        return real(original, mask, answer, grow, feather)

    monkeypatch.setattr(localedit, "compose_file", spy)
    wait_for(client, local_edit(client, options={"local_edit": {"base": 1, "grow": 16, "feather": 24}})["id"])
    assert seen == [(16, 24)]  # in that order: grow, then feather


def test_a_mask_made_smaller_than_the_picture_is_scaled_to_it(client):
    small = mask_png(box=(30, 20, 60, 45), size=(96, 64))  # half the size: the same marked region, 60x40 to 120x90 in the picture's own pixels
    run = wait_for(client, local_edit(client, mask=small)["id"])
    original = Image.open(io.BytesIO(noisy())).convert("RGB")
    assert inside(localedit.changed_box(original, open_result(client, run).convert("RGB")), grown_box((58, 38, 124, 94), 40))


def test_the_runs_record_says_it_was_a_local_edit_with_the_mask_among_its_inputs(client):
    run = wait_for(client, local_edit(client, options={"local_edit": {"base": 1, "grow": 10, "feather": 6}})["id"])
    assert run["options"]["local_edit"] == {"base": 1, "grow": 10, "feather": 6}
    assert run["options"]["roles"] == ["reference", "mask"]
    assert [(i["position"], i["role"]) for i in run["inputs"]] == [(1, "reference"), (2, "mask")]  # the card shows the picture and the mask that were sent
    assert run["prompt"] == "make the sky green"  # the words the person typed are what the card shows


# ---------------------------------------------------------------- what the model is sent
def test_the_model_is_sent_the_picture_with_the_region_outlined_and_never_the_mask(client):
    run = wait_for(client, local_edit(client)["id"])
    jobs = client.app.state.jobs
    sent = jobs._job_for(jobs.db.get_run(run["id"]))
    assert len(sent["input_paths"]) == 1 and sent["input_paths"][0].endswith("marked.png")  # one picture: the outlined one (the mask is not a numbered image)
    marked = Image.open(client.app.state.storage.abs(sent["input_paths"][0])).convert("RGB")
    original = Image.open(io.BytesIO(noisy())).convert("RGB")
    assert marked.size == SIZE
    assert all(marked.getpixel((x, y)) == original.getpixel((x, y)) for x in range(62, 118, 3) for y in range(42, 88, 3))  # the inside is the picture's own
    assert marked.getpixel((58, 65)) == (255, 0, 0)  # and the line is just outside the marked edge


def test_the_words_the_model_gets_say_what_the_red_line_means_and_the_words_typed_are_kept(client):
    run = wait_for(client, local_edit(client)["id"])
    row = client.app.state.jobs.db.get_run(run["id"])
    assert row["prompt"] == "make the sky green"
    assert row["effective_prompt"].startswith("make the sky green. ") and "red outline" in row["effective_prompt"]


def test_the_sentence_can_be_changed_or_turned_off_in_the_settings(client_factory):
    custom = client_factory(local_edit_hint="Only the outlined part.")
    run = wait_for(custom, local_edit(custom, prompt="make it blue!")["id"])
    assert custom.app.state.jobs.db.get_run(run["id"])["effective_prompt"] == "make it blue! Only the outlined part."  # no full stop is added after a "!"
    plain = client_factory(local_edit_hint="")
    run = wait_for(plain, local_edit(plain)["id"])
    assert plain.app.state.jobs.db.get_run(run["id"])["effective_prompt"] == "make the sky green"


def test_other_pictures_are_sent_as_they_are_after_the_outlined_one_and_the_result_follows_the_edited_picture(client):
    run = wait_for(client, local_edit(client, extra=[image_bytes((0, 0, 255), (100, 100))])["id"])  # a square reference as image 2, the mask is image 3
    assert [(i["position"], i["role"]) for i in run["inputs"]] == [(1, "reference"), (2, "reference"), (3, "mask")]
    jobs = client.app.state.jobs
    sent = jobs._job_for(jobs.db.get_run(run["id"]))
    assert [path.rsplit("/", 1)[-1] for path in sent["input_paths"]] == ["marked.png", "2.png"]
    assert open_result(client, run).size == SIZE  # not the square reference's shape
    stored = jobs.db.get_run(run["id"])
    assert abs(stored["width"] / stored["height"] - SIZE[0] / SIZE[1]) < 0.02  # and the model worked at the edited picture's shape, not the last image's: the answer lines up with it when it is put back


def test_a_mask_taken_from_an_earlier_run_can_be_used_again(client):
    first = wait_for(client, local_edit(client)["id"])
    again = create_edit(client, "again", [{"image_id": first["inputs"][0]["id"]}, {"image_id": first["inputs"][1]["id"], "role": "mask"}], local_edit={"base": 1})
    assert wait_for(client, again["id"])["status"] == "done"


def test_if_the_outlined_picture_cannot_be_made_the_run_fails_in_words(client, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(localedit, "prepare_marked_file", broken)
    run = wait_for(client, local_edit(client)["id"])
    assert run["status"] == "failed" and "could not be prepared" in run["error"]["message"] and "disk full" in run["error"]["message"]


# ---------------------------------------------------------------- what is refused, at the field, with nothing left behind
def refused(client, body, where):
    response = client.post("/api/runs", json=body)
    assert response.status_code == 422, response.text
    errors = [e for e in response.json()["detail"] if e["loc"][1:] == where]
    assert errors, response.json()
    assert client.get("/api/runs").json()["runs"] == []  # nothing was queued
    return errors[0]["msg"]


def test_a_local_edit_needs_exactly_one_mask(client):
    picture = stage(client, noisy())
    body = edit_body("x", [{"upload_id": picture["upload_id"]}], local_edit={"base": 1})
    assert "needs exactly one mask" in refused(client, body, ["input_images"])
    two = [{"upload_id": picture["upload_id"]}, {"upload_id": stage(client, mask_png())["upload_id"], "role": "mask"}, {"upload_id": stage(client, mask_png())["upload_id"], "role": "mask"}]
    assert "takes one mask" in refused(client, edit_body("x", two, local_edit={"base": 1}), ["input_images"])


def test_the_picture_to_edit_must_be_one_of_the_images_and_not_the_mask(client):
    given = refs(client)
    assert "Must be between 1 and the number of images (2)" in refused(client, edit_body("x", given, local_edit={"base": 3}), ["options", "local_edit", "base"])
    assert "can't be the mask" in refused(client, edit_body("x", given, local_edit={"base": 2}), ["options", "local_edit", "base"])


def test_a_local_edit_cannot_also_ask_for_a_transparent_result(client):
    assert "transparent" in refused(client, edit_body("x", refs(client), local_edit={"base": 1}, transparent=True), ["options", "local_edit"])


def test_a_local_edit_is_for_edit_runs_only(client):
    body = {"mode": "generate", "prompt": "x", "options": {"steps": 3, "local_edit": {"base": 1}}}
    assert "only used in Edit" in refused(client, body, ["options", "local_edit"])
    music = {"mode": "music", "prompt": "x", "options": {"local_edit": {"base": 1}}}
    assert client.post("/api/runs", json=music).status_code == 422


def test_the_edge_has_limits(client):
    for bad in ({"base": 1, "grow": 65}, {"base": 1, "feather": -1}, {"base": 0}):
        assert client.post("/api/runs", json=edit_body("x", refs(client), local_edit=bad)).status_code == 422


def test_a_mask_for_another_shape_is_refused_where_it_is_in_the_list_of_images(client):
    wrong = mask_png(box=(10, 10, 50, 50), size=(100, 100))  # square, for a 3:2 picture
    message = refused(client, edit_body("x", refs(client, mask=wrong), local_edit={"base": 1}), ["input_images", 1])
    assert "Image 2 is the mask" in message and "not the same shape" in message


def test_a_mask_with_nothing_marked_is_refused_in_words(client):
    empty = io.BytesIO()
    Image.new("L", SIZE, 0).save(empty, "PNG")
    message = refused(client, edit_body("x", refs(client, mask=empty.getvalue()), local_edit={"base": 1}), ["input_images", 1])
    assert "Nothing is marked" in message


def test_a_refused_local_edit_leaves_the_uploads_where_they_were(client):
    given = refs(client, mask=mask_png(size=(100, 100)))
    assert client.post("/api/runs", json=edit_body("x", given, local_edit={"base": 1})).status_code == 422
    fixed = [given[0], {"upload_id": stage(client, mask_png())["upload_id"], "role": "mask"}]
    assert client.post("/api/runs", json=edit_body("x", fixed, local_edit={"base": 1})).status_code == 201  # the picture's upload was not used up by the refusal


def test_an_edit_that_has_a_mask_and_no_local_edit_is_what_it_always_was(client):
    run = wait_for(client, create_edit(client, "as before", refs(client))["id"])  # the mask is a display-only input: the model is sent every image, as before
    jobs = client.app.state.jobs
    assert len(jobs._job_for(jobs.db.get_run(run["id"]))["input_paths"]) == 2
    assert "local_edit" not in run["options"]


def test_an_ordinary_run_has_no_local_edit_in_its_record(client):
    assert "local_edit" not in wait_for(client, create_run(client, "plain")["id"])["options"]


# ---------------------------------------------------------------- the setting and the limits the page reads
def test_the_capabilities_tell_the_page_the_edges_limits_and_defaults(client):
    assert client.get("/api/capabilities").json()["limits"]["local_edit"] == {
        "grow": {"min": 0, "max": localedit.GROW_MAX, "default": localedit.GROW_DEFAULT},
        "feather": {"min": 0, "max": localedit.FEATHER_MAX, "default": localedit.FEATHER_DEFAULT},
        "big_edge_divisor": localedit.BIG_EDGE_DIVISOR}  # (1.30: a big TIFF's edge may be up to this fraction of its long side, DESIGN.md §49.5)


def test_the_hint_setting_is_the_default_when_empty_none_when_off_and_what_was_written_otherwise():
    from pathlib import Path
    import re

    from studio.config import ConfigError, LOCAL_EDIT_HINT, Settings

    name = "STUDIO_LOCAL_EDIT_HINT"
    assert Settings.from_env({}).local_edit_hint == LOCAL_EDIT_HINT
    assert Settings.from_env({name: ""}).local_edit_hint == LOCAL_EDIT_HINT  # the compose file passes an empty value when the line is not set
    assert Settings.from_env({name: " OFF "}).local_edit_hint == ""
    assert Settings.from_env({name: " Only the outlined part. "}).local_edit_hint == "Only the outlined part."
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({name: "x" * 501})
    repo = Path(__file__).resolve().parents[2]
    compose = (repo / "compose.yaml").read_text(encoding="utf-8")
    assert len(re.findall(rf"^\s+{name}: \$\{{{name}:-\}}$", compose, flags=re.M)) == 1  # passed on, once, and empty when not set: the default
    example = (repo / ".env.example").read_text(encoding="utf-8")
    assert len(re.findall(rf"^{name}=$", example, flags=re.M)) == 1  # shown once, and empty


def test_a_run_whose_mask_has_gone_fails_in_words_and_not_with_an_internal_error(client, monkeypatch):
    jobs = client.app.state.jobs
    real = jobs._compose_local

    def mask_gone(row, local, answer):
        monkeypatch.setattr(jobs.db, "inputs_for_runs", lambda ids: {i: [] for i in ids})
        return real(row, local, answer)

    monkeypatch.setattr(jobs, "_compose_local", mask_gone)
    run = wait_for(client, local_edit(client)["id"])
    assert run["status"] == "failed" and "mask of this local edit is missing" in run["error"]["message"]
