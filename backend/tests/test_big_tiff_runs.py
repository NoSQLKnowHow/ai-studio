"""Big TIFFs through the server, with the fake pipeline (DESIGN.md §49, criteria 547 to 560): upload a master, edit a part of it, download the TIFF.

The pieces (`tiffmaster.py`, `bigedit.py`) have their own tests with real TIFF files; these tests are about the whole trip and the promises a person is given:
  - **the upload keeps the file exactly as it came** (bytes, profile and all) and shows a small preview of it; a file the studio cannot edit in place (compressed, rotated by a tag, BigTIFF,
    too many megapixels, too many megabytes) is refused at once, in words, and leaves nothing behind;
  - **a local edit of a master changes only the marked part**: the result TIFF is the master's bytes everywhere but the pixels of the part and its edge, which is the one promise the whole
    feature exists for, checked against a file written by a different piece of code (`tiff_support`) and with an answer that is different in every pixel;
  - **the model is sent a window, not the whole picture**, and the master itself is never touched (a later edit starts from a hard link of a result, and a result outlives the run it was linked from);
  - **the TIFF can be downloaded** exactly as it is on the disk, and a picture that has none says so (404).
"""

from __future__ import annotations

import io
import os
import struct

import numpy as np
import pytest
from conftest import create_edit, create_run, stage, wait_for
from PIL import Image, ImageDraw
from tiff_support import random_picture, write_tiff

from studio import bigedit, localedit, tiffmaster as T

FAKE_PROFILE = b"a profile the file must keep, bytes and all " + bytes(range(150))
W, H = 1500, 1000  # a 3:2 master: big enough for a window (768 pixels) that is smaller than the picture each way
OPTIONS = dict(icc=FAKE_PROFILE, rows_per_strip=64)  # what both the master and the oracle are written with: the same layout, so only the pixels can differ
MASK_SIZE = (300, 200)  # the page's mask is on a smaller grid than the master (the same shape): it is scaled to the master
MASK_BOX = (120, 80, 180, 120)  # the marked part, on the mask's grid: (600, 400) to (900, 600) in the master's pixels


def tiff_file(tmp_path, name="master.tif", array=None, **options):
    """Write a master (random 16-bit pixels unless given) and return its bytes and the array."""
    array = random_picture(H, W, 3, 16, seed=3) if array is None else array
    path = tmp_path / name
    write_tiff(path, array, **{**OPTIONS, **options})
    return path.read_bytes(), array


def mask_png(box=MASK_BOX, size=MASK_SIZE) -> bytes:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rectangle(box, fill=255)
    out = io.BytesIO()
    mask.save(out, "PNG")
    return out.getvalue()


def upload_master(client, tmp_path, expect=201, **options):
    data, array = tiff_file(tmp_path, **options)
    return stage(client, data, expect=expect, **{"Content-Type": "image/tiff"}), data, array


def local_edit_of(client, refs, expect=201, options=None, prompt="make the sky green"):
    return create_edit(client, prompt, refs, expect=expect, **{"local_edit": {"base": 1}, **(options or {})})


def edit_master(client, tmp_path, **kwargs):
    """Upload a master and a mask for it and run a local edit; returns the finished run, the master's bytes and its pixels."""
    up, data, array = upload_master(client, tmp_path)
    mask = stage(client, mask_png())
    run = local_edit_of(client, [{"upload_id": up["upload_id"]}, {"upload_id": mask["upload_id"], "role": "mask"}], **kwargs)
    return wait_for(client, run["id"]), data, array


def pixels_of(path):
    """Every pixel of a TIFF, read by the studio's own reader (which has its own tests against files from another writer)."""
    info = T.inspect_master(path)
    return T.read_window(path, info, (0, 0, info.width, info.height))


def result_files(client, run, index=0):
    """(preview PNG, TIFF master) of one result picture, on the disk."""
    storage = client.app.state.storage
    path = client.app.state.db.get_image(run["images"][index]["id"])["path"]
    return storage.abs(path), storage.master_path(path)


# ---------------------------------------------------------------- the upload
def test_an_uploaded_tiff_is_kept_as_it_came_and_shown_by_a_preview(client, tmp_path, monkeypatch):
    monkeypatch.setattr(bigedit, "PREVIEW_LONG_SIDE", 500)  # (so that a small test file is also scaled down, as a real one is)
    up, data, _ = upload_master(client, tmp_path)
    storage = client.app.state.storage
    assert (up["width"], up["height"]) == (W, H), "the picture's size is the master's, not the preview's"
    assert up["master"]["bits"] == 16 and up["master"]["has_profile"] is True
    assert (storage.staged / f"{up['upload_id']}.tif").read_bytes() == data, "the master is the file that was sent, byte for byte"
    with Image.open(storage.staged / f"{up['upload_id']}.png") as preview:
        assert max(preview.size) == 500 and preview.info["icc_profile"] == FAKE_PROFILE, "the preview carries the profile as a tag, and applies none"
    assert client.get(up["url"]).status_code == 200 and client.get(up["thumb_url"]).status_code == 200


def test_a_picture_with_a_tiff_says_so_and_the_tiff_downloads_as_it_is(client, tmp_path):
    up, data, _ = upload_master(client, tmp_path)
    got = client.get(f"/api/images/{up['upload_id']}/tiff")
    assert got.status_code == 200 and got.headers["content-type"] == "image/tiff" and got.content == data
    assert "attachment" in client.get(f"/api/images/{up['upload_id']}/tiff?download=1").headers["content-disposition"]
    plain = stage(client, _png())
    assert client.get(f"/api/images/{plain['upload_id']}/tiff").status_code == 404, "an ordinary picture has no TIFF"
    assert client.get("/api/images/" + "0" * 32 + "/tiff").status_code == 404


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), (9, 9, 9)).save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize("options, words", [
    ({"compression": 5}, "no compression"),  # LZW: refused with what to do about it (the studio edits the pixels in place, which needs them stored as they are)
    ({"orientation": 6}, "orientation"),
    ({"planar": 2}, "plane"),
])
def test_a_tiff_that_cannot_be_edited_in_place_is_refused_in_words_and_leaves_nothing(client, tmp_path, options, words):
    data, _ = tiff_file(tmp_path, **options)
    response = client.post("/api/uploads", content=data, headers={"Content-Type": "image/tiff"})
    assert response.status_code == 415 and words in response.json()["detail"].lower(), response.text
    storage = client.app.state.storage
    assert list(storage.staged.iterdir()) == [], "no half file is left behind"


def test_a_bigtiff_is_refused_in_words(client, tmp_path):
    response = client.post("/api/uploads", content=b"II+\x00\x08\x00\x00\x00" + bytes(64), headers={"Content-Type": "image/tiff"})
    assert response.status_code == 415 and "BigTIFF" in response.json()["detail"]
    assert list(client.app.state.storage.staged.iterdir()) == []


def test_too_many_megapixels_are_refused_before_anything_is_kept(client_factory, tmp_path):
    client = client_factory(max_master_mp=1)  # the master is 1.5 megapixels
    data, _ = tiff_file(tmp_path)
    response = client.post("/api/uploads", content=data, headers={"Content-Type": "image/tiff"})
    assert response.status_code == 413 and "STUDIO_MAX_MASTER_MP" in response.json()["detail"], response.text
    assert list(client.app.state.storage.staged.iterdir()) == []


def test_too_many_megabytes_are_refused_whether_the_size_was_declared_or_not(client_factory, tmp_path):
    client = client_factory(max_master_mb=1)  # the master is about 9 MB
    data, _ = tiff_file(tmp_path)
    declared = client.post("/api/uploads", content=data, headers={"Content-Type": "image/tiff"})
    assert declared.status_code == 413 and "STUDIO_MAX_MASTER_MB" in declared.json()["detail"], declared.text
    streamed = client.post("/api/uploads", content=(data[i:i + 65536] for i in range(0, len(data), 65536)), headers={"Content-Type": "image/tiff"})
    assert streamed.status_code == 413, "a body with no declared length is stopped while it arrives"
    assert list(client.app.state.storage.staged.iterdir()) == [], "the part of a refused file that arrived is removed"


def test_an_ordinary_upload_still_has_its_own_smaller_limit(client_factory):
    client = client_factory(max_upload_mb=1, max_master_mb=100)
    big = b"\x89PNG\r\n\x1a\n" + bytes(2 * 1024 * 1024)
    assert client.post("/api/uploads", content=big).status_code == 413


def test_a_tiff_streamed_in_pieces_is_the_same_file(client, tmp_path):
    data, _ = tiff_file(tmp_path)
    response = client.post("/api/uploads", content=(data[i:i + 4096] for i in range(0, len(data), 4096)), headers={"Content-Type": "image/tiff"})
    assert response.status_code == 201, response.text
    assert (client.app.state.storage.staged / f"{response.json()['upload_id']}.tif").read_bytes() == data


def test_a_disk_without_room_for_a_declared_size_is_told_before_the_file_is_stored(client, tmp_path, monkeypatch):
    """A TIFF is kept as it is, then copied for each edit's result: the disk needs about three times its size. A body that says how big it is is judged by that before a byte is written."""
    data, _ = tiff_file(tmp_path)
    monkeypatch.setattr("studio.api.shutil.disk_usage", lambda path: type("U", (), {"free": len(data) * 2, "total": 1, "used": 1})())
    response = client.post("/api/uploads", content=data, headers={"Content-Type": "image/tiff"})
    assert response.status_code == 507 and "three times" in response.json()["detail"], response.text
    assert list(client.app.state.storage.staged.iterdir()) == []
    monkeypatch.setattr("studio.api.shutil.disk_usage", lambda path: type("U", (), {"free": len(data) * 3, "total": 1, "used": 1})())
    assert client.post("/api/uploads", content=data, headers={"Content-Type": "image/tiff"}).status_code == 201, "three times its size is enough"


def test_the_edge_limit_of_a_picture():
    """64 for an ordinary picture whatever its size; for a master a sixteenth of the long side, never less than 64 and never more than 1024."""
    assert localedit.edge_limit((100000, 100)) == 64 and localedit.edge_limit((100000, 100), False) == 64
    assert localedit.edge_limit((800, 600), True) == 64
    assert localedit.edge_limit((1500, 1000), True) == 93
    assert localedit.edge_limit((11648, 8736), True) == 728
    assert localedit.edge_limit((60000, 40000), True) == 1024


def test_the_capabilities_say_how_big_a_master_may_be(client):
    assert client.get("/api/capabilities").json()["limits"]["master"] == {"max_mb": 1500, "max_mp": 250}


# ---------------------------------------------------------------- the local edit
def test_a_local_edit_of_a_master_changes_only_the_marked_part_and_the_file_is_the_masters_everywhere_else(client, tmp_path):
    run, data, original = edit_master(client, tmp_path)
    assert run["status"] == "done", run
    png, tif = result_files(client, run)
    assert tif.is_file() and png.is_file()
    result = pixels_of(tif)
    changed = np.argwhere((result != original).any(axis=2))
    assert len(changed), "the model's work is in the picture"
    reach = localedit.reach_of(8, 12)
    top, left = changed.min(axis=0)
    bottom, right = changed.max(axis=0) + 1
    assert (left, top, right, bottom) != (0, 0, W, H) and left >= 600 - reach and top >= 400 - reach and right <= 900 + reach and bottom <= 600 + reach, \
        "nothing outside the marked part and its edge is different"
    assert (result[450:550, 650:850] != original[450:550, 650:850]).any(axis=2).mean() > 0.9, "the middle of the marked part is the model's"
    oracle = tmp_path / "oracle.tif"
    write_tiff(oracle, result, **OPTIONS)  # the same file written with the result's pixels by another piece of code: the headers, the profile and the notes are the master's own
    assert tif.read_bytes() == oracle.read_bytes()
    assert result.dtype == original.dtype == np.uint16, "16 bits in, 16 bits out"


def test_the_result_has_a_preview_and_the_pictures_size_is_the_masters(client, tmp_path):
    run, _, _ = edit_master(client, tmp_path)
    image = run["images"][0]
    assert (image["width"], image["height"]) == (W, H)
    assert image["master"]["url"].endswith(f"/api/images/{image['id']}/tiff") and image["master"]["bytes"] == result_files(client, run)[1].stat().st_size
    assert client.get(image["url"]).headers["content-type"] == "image/png"
    got = client.get(image["master"]["download_url"])
    assert got.status_code == 200 and got.content == result_files(client, run)[1].read_bytes()
    assert got.headers["content-disposition"].count(".tif") >= 1


def test_the_model_is_sent_a_window_of_the_master_not_the_whole_picture(client, tmp_path):
    run, _, _ = edit_master(client, tmp_path)
    marked = client.app.state.storage.run_inputs_dir(run["id"]) / "marked.png"
    with Image.open(marked) as sent:
        assert sent.size == (bigedit.WINDOW_MIN, bigedit.WINDOW_MIN), "a 768 pixel window around the marked part, at the master's own detail"
    row = client.app.state.db.get_run(run["id"])  # (the run's own size is the size the model was asked for: it is not in the payload)
    assert 0.9 < row["width"] / row["height"] < 1.1, "the model's size follows the window's shape (square here), not the master's 3:2"


def test_the_master_is_never_touched_a_later_edit_starts_from_a_link_and_a_result_outlives_its_run(client, tmp_path):
    first, data, original = edit_master(client, tmp_path)
    _, first_tif = result_files(client, first)
    first_bytes = first_tif.read_bytes()
    mask = stage(client, mask_png((10, 10, 70, 60)))  # another part, this time of the first RESULT
    second = wait_for(client, local_edit_of(client, [{"image_id": first["images"][0]["id"]}, {"upload_id": mask["upload_id"], "role": "mask"}])["id"])
    assert second["status"] == "done", second
    assert first_tif.read_bytes() == first_bytes, "the first result is exactly what it was"
    storage = client.app.state.storage
    inputs = storage.run_inputs_dir(second["id"])
    linked = [path for path in inputs.iterdir() if path.suffix == ".tif"]
    assert len(linked) == 1 and os.path.samestat(os.stat(linked[0]), os.stat(first_tif)), "the run's copy of a master is a hard link (a copy of 600 MB per edit would fill a disk)"
    second_result = pixels_of(result_files(client, second)[1])
    changed = np.argwhere((second_result != pixels_of(first_tif)).any(axis=2))
    assert changed.min(axis=0)[1] < 100, "the second edit changed the part near the top left that it marked"
    assert (second_result[600:, 600:] == pixels_of(first_tif)[600:, 600:]).all(), "and nothing else"


# ---------------------------------------------------------------- what is refused when the run is queued
def test_the_edge_may_be_as_wide_as_a_sixteenth_of_a_masters_long_side_and_no_wider(client, tmp_path):
    limit = localedit.edge_limit((W, H), True)
    assert limit == W // localedit.BIG_EDGE_DIVISOR == 93
    up, _, _ = upload_master(client, tmp_path)
    mask = stage(client, mask_png())
    refs = [{"upload_id": up["upload_id"]}, {"upload_id": mask["upload_id"], "role": "mask"}]
    over = client.post("/api/runs", json={"mode": "edit", "prompt": "x", "input_images": refs, "options": {"steps": 3, "local_edit": {"base": 1, "grow": limit + 1}}})
    assert over.status_code == 422 and f"at most {limit}" in over.text
    ok = client.post("/api/runs", json={"mode": "edit", "prompt": "x", "input_images": refs, "options": {"steps": 3, "local_edit": {"base": 1, "grow": limit, "feather": limit}}})
    assert ok.status_code == 201, ok.text


def test_an_ordinary_pictures_edge_is_still_at_most_64(client):
    base, mask = stage(client, _png()), stage(client, mask_png(box=(10, 8, 30, 20), size=(40, 30)))
    refs = [{"upload_id": base["upload_id"]}, {"upload_id": mask["upload_id"], "role": "mask"}]
    response = client.post("/api/runs", json={"mode": "edit", "prompt": "x", "input_images": refs, "options": {"steps": 3, "local_edit": {"base": 1, "grow": 65}}})
    assert response.status_code == 422 and "at most 64" in response.text
    nonsense = client.post("/api/runs", json={"mode": "edit", "prompt": "x", "input_images": refs, "options": {"steps": 3, "local_edit": {"base": 1, "grow": 5000}}})
    assert nonsense.status_code == 422


def test_a_mask_of_another_shape_is_refused_at_the_mask_for_a_master_too(client, tmp_path):
    up, _, _ = upload_master(client, tmp_path)
    mask = stage(client, mask_png(box=(10, 10, 50, 50), size=(200, 200)))
    response = client.post("/api/runs", json={"mode": "edit", "prompt": "x", "input_images": [{"upload_id": up["upload_id"]}, {"upload_id": mask["upload_id"], "role": "mask"}],
                                              "options": {"steps": 3, "local_edit": {"base": 1}}})
    assert response.status_code == 422 and "shape" in response.text.lower()


def test_a_tiff_that_is_not_the_picture_it_was_added_as_is_refused_and_can_be_added_again(client, tmp_path):
    """The page and the database say one size and the file on the disk another (a file swapped or damaged since): the window would be worked out for the wrong picture, so the edit is refused
    in words, at the picture, before anything is queued."""
    up, _, _ = upload_master(client, tmp_path)
    (client.app.state.storage.staged / f"{up['upload_id']}.tif").write_bytes(tiff_file(tmp_path, "other.tif", array=random_picture(500, 750, 3, 16, seed=9))[0])
    mask = stage(client, mask_png())
    response = client.post("/api/runs", json={"mode": "edit", "prompt": "x", "input_images": [{"upload_id": up["upload_id"]}, {"upload_id": mask["upload_id"], "role": "mask"}],
                                              "options": {"steps": 3, "local_edit": {"base": 1}}})
    assert response.status_code == 422 and "not the picture it was added as" in response.text and "Add it again" in response.text, response.text


def test_a_disk_without_room_for_the_result_is_told_before_the_run_is_queued(client, tmp_path, monkeypatch):
    up, _, _ = upload_master(client, tmp_path)
    mask = stage(client, mask_png())
    monkeypatch.setattr("studio.jobs.shutil.disk_usage", lambda path: type("U", (), {"free": 5 * 1024 * 1024, "total": 1, "used": 1})())
    response = client.post("/api/runs", json={"mode": "edit", "prompt": "x", "input_images": [{"upload_id": up["upload_id"]}, {"upload_id": mask["upload_id"], "role": "mask"}],
                                              "options": {"steps": 3, "local_edit": {"base": 1}}})
    assert response.status_code == 507 and "disk" in response.json()["detail"].lower(), response.text
    assert client.get(f"/api/images/{up['upload_id']}").status_code == 200, "the upload is still there for another try"


# ---------------------------------------------------------------- an edit that is not a local edit
def test_a_plain_edit_of_a_master_works_on_its_preview_and_makes_an_ordinary_picture(client, tmp_path):
    up, _, _ = upload_master(client, tmp_path)
    run = wait_for(client, create_edit(client, "make it night", [{"upload_id": up["upload_id"]}])["id"])
    assert run["status"] == "done", run
    assert "master" not in run["images"][0], "the result is an ordinary picture: the model made all of it"
    assert not result_files(client, run)[1].exists()


# ---------------------------------------------------------------- the files go with their picture, and only theirs
def test_deleting_one_picture_takes_its_tiff_and_leaves_the_others(client_factory, tmp_path):
    client = client_factory(bin_days=0)  # no bin: Delete forever at once
    run, _, _ = edit_master(client, tmp_path, options={"num_images": 2})
    assert len(run["images"]) == 2
    (png0, tif0), (png1, tif1) = result_files(client, run, 0), result_files(client, run, 1)
    assert tif0.is_file() and tif1.is_file()
    assert client.delete(f"/api/images/{run['images'][0]['id']}").status_code == 204
    assert not png0.exists() and not tif0.exists(), "the picture, its preview and its TIFF go together"
    assert png1.is_file() and tif1.is_file(), "the other picture of the run keeps both"


def test_a_deleted_run_takes_its_tiffs_but_an_edit_made_from_one_keeps_its_own_link(client_factory, tmp_path):
    client = client_factory(bin_days=0)
    first, _, _ = edit_master(client, tmp_path)
    _, first_tif = result_files(client, first)
    first_bytes = first_tif.read_bytes()
    mask = stage(client, mask_png((10, 10, 70, 60)))
    second = wait_for(client, local_edit_of(client, [{"image_id": first["images"][0]["id"]}, {"upload_id": mask["upload_id"], "role": "mask"}])["id"])
    assert second["status"] == "done", second
    assert client.delete(f"/api/runs/{first['id']}").status_code == 204
    assert not first_tif.exists(), "the first run's TIFF is gone with it"
    storage = client.app.state.storage
    linked = [path for path in storage.run_inputs_dir(second["id"]).iterdir() if path.suffix == ".tif"]
    assert len(linked) == 1 and linked[0].read_bytes() == first_bytes, "the second run's own copy of what it was made from is still whole"
    assert result_files(client, second)[1].is_file()


def test_a_staged_tiff_that_is_deleted_or_expires_leaves_no_file(client, tmp_path):
    up, _, _ = upload_master(client, tmp_path)
    storage = client.app.state.storage
    assert (storage.staged / f"{up['upload_id']}.tif").is_file()
    assert client.delete(f"/api/uploads/{up['upload_id']}").status_code == 204
    assert list(storage.staged.iterdir()) == [], "the master and the preview both"


def test_the_sweep_removes_an_expired_tiff_with_its_preview_and_an_orphan_master_but_not_a_new_one(client_factory, tmp_path):
    """A master is 600 MB: an upload nobody used must not sit on the disk for ever, and a master whose database row is gone (a crash between the two writes) is swept as an orphan."""
    from datetime import datetime, timedelta, timezone
    from studio.serialize import format_ts
    client = client_factory(quiet=True, upload_ttl_hours=24)
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    old, new = (upload_master(client, tmp_path / name)[0] for name in ("a", "b"))  # two masters, in a folder each (they are written with the same name)
    storage = client.app.state.storage
    with client.app.state.db.tx() as c:
        c.execute("UPDATE images SET created_at=? WHERE id=?", (format_ts(datetime.now(timezone.utc) - timedelta(hours=25)), old["upload_id"]))
    orphan = storage.staged / f"{'e' * 32}.tif"
    orphan.write_bytes(b"II*\x00" + bytes(100))
    os.utime(orphan, (0, 0))  # long ago
    assert client.portal.call(client.app.state.jobs.sweep_uploads) >= 1
    left = sorted(path.name for path in storage.staged.iterdir())
    assert left == sorted([f"{new['upload_id']}.png", f"{new['upload_id']}.tif"]), left


# ---------------------------------------------------------------- what is not offered for a picture that has a master
def test_make_4k_and_enlarge_are_not_offered_for_a_picture_with_a_tiff_and_are_refused_if_asked(client, tmp_path):
    """The PNG of such a picture is only a preview: a 4K copy of it would be a worse picture than the master it stands for. The master here (2250 x 1500) is one that Make 4K WOULD take if
    it were an ordinary picture (it needs less than a 2x enlargement), which the first assertion shows, so the rest is the master's doing and not the size's."""
    array = random_picture(1500, 2250, 3, 16, seed=5)
    up, _, _ = upload_master(client, tmp_path, array=array)
    ordinary = wait_for(client, create_run(client, "a harbour", width=2048, height=1344, steps=2)["id"])["images"][0]  # (a size Make 4K takes: under a 2x enlargement)
    assert ordinary["can_4k"] is True, "an ordinary picture of about this size is offered Make 4K"
    mask = stage(client, mask_png())
    run = wait_for(client, local_edit_of(client, [{"upload_id": up["upload_id"]}, {"upload_id": mask["upload_id"], "role": "mask"}])["id"])
    assert run["status"] == "done", run
    image = run["images"][0]
    assert image["can_4k"] is False and image["four_k_size"] is None and image["can_enlarge"] is False and image["enlarge_size"] is None
    for route in ("4k", "enlarge"):
        response = client.post(f"/api/images/{image['id']}/{route}")
        assert response.status_code in (409, 422) and "TIFF" in response.text, (route, response.status_code, response.text)
