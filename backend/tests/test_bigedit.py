"""A local edit on a big TIFF, the window and the way back (DESIGN.md §49.3, criteria 539 to 546), with real TIFF files written by `tiff_support`.

`studio/bigedit.py` works on a window of the master and puts the model's answer back into a COPY of it. What these protect, in a person's terms:
  - **the guarantee, kept at the master's own numbers**: with an answer different in every pixel (the worst a model can do), every pixel of the result outside the marked part and its edge is
    the master's, in all 16 bits, and the file is the master's bytes everywhere but those pixels (profile, XMP and every tag included);
  - **the model is shown a window at native detail**, big enough to see what the marked part is in, and the same window is found again when the answer comes back;
  - **nothing is converted**: the profile goes into the preview as a tag and the numbers are the file's.
"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw
from tiff_support import random_picture, write_tiff

from studio import bigedit, localedit, tiffmaster as T

FAKE_PROFILE = b"a profile the file must keep, bytes and all " + bytes(range(150))
W, H = 1200, 800  # a 3:2 master


def master(tmp_path, bits=16, order="<", **options):
    """A master TIFF (random pixels) and the array it holds."""
    array = random_picture(H, W, 3, bits, seed=7)
    path = tmp_path / "master.tif"
    write_tiff(path, array, order=order, icc=FAKE_PROFILE, **options)
    return path, array, T.inspect_master(path)


def mask_file(tmp_path, box=(100, 80, 140, 120), size=(300, 200), name="mask.png", ellipse=False):
    """A mask on its own grid (the page's, much smaller than the master) with a marked rectangle or oval."""
    mask = Image.new("L", size, 0)
    (ImageDraw.Draw(mask).ellipse if ellipse else ImageDraw.Draw(mask).rectangle)(box, fill=255)
    path = tmp_path / name
    mask.save(path)
    return path


# ---------------------------------------------------------------- the window
def test_the_marked_box_is_the_masks_box_in_the_masters_pixels_rounded_outward():
    mask = Image.new("L", (300, 200), 0)
    ImageDraw.Draw(mask).rectangle((100, 80, 139, 119), fill=255)  # 100..140 x 80..120 on the mask's grid; the master is 4 times as big
    assert bigedit.marked_box(mask, (W, H)) == (400, 320, 560, 480)


def test_a_mask_of_another_shape_or_with_nothing_marked_has_no_box():
    with pytest.raises(localedit.MaskError, match="not the same shape"):
        bigedit.marked_box(Image.new("L", (100, 100), 255), (W, H))
    with pytest.raises(localedit.MaskError, match="Nothing is marked"):
        bigedit.marked_box(Image.new("L", (300, 200), 0), (W, H))


@pytest.mark.parametrize("marked", [(500, 300, 520, 320), (0, 0, 30, 30), (W - 40, H - 40, W, H), (100, 100, 1100, 700), (0, 0, W, H)])
def test_the_window_holds_the_marked_part_and_its_edge_and_stays_inside_the_picture(marked):
    window = bigedit.window_for((W, H), marked, grow=8, feather=12)
    left, top, right, bottom = window.box
    assert 0 <= left < right <= W and 0 <= top < bottom <= H
    reach = localedit.reach_of(8, 12)
    assert left <= max(0, marked[0] - reach) and top <= max(0, marked[1] - reach) and right >= min(W, marked[2] + reach) and bottom >= min(H, marked[3] + reach)


def test_a_small_part_gets_a_window_with_scene_around_it_and_a_large_one_gets_context_in_proportion():
    tiny = bigedit.window_for((W, H), (600, 400, 620, 420), 8, 12)
    assert tiny.width >= bigedit.WINDOW_MIN and tiny.height >= bigedit.WINDOW_MIN
    reach = localedit.reach_of(8, 12)
    # a part 1000 x 600 in a big picture: context of half its larger side (500) and the edge's reach, on each side
    big = bigedit.window_for((4000, 3000), (1500, 1200, 2500, 1800), 8, 12)
    assert (big.width, big.height) == (1000 + 2 * (reach + 500), 600 + 2 * (reach + 500))
    # and a small one gets the least context there is (128), then the least window (768)
    assert bigedit.window_for((4000, 3000), (1500, 1200, 1600, 1300), 8, 12).width == bigedit.WINDOW_MIN


def test_a_part_that_is_small_for_its_edge_still_gets_the_minimum_context():
    """Context is half the part's size but never less than 128 pixels: with a wide edge (reach 140) a 240 pixel part is wider than the 768 pixel minimum window needs, and half its size (120) would
    give it less scene than the minimum, so the window is the part plus two reaches plus two times 128."""
    assert localedit.reach_of(60, 60) == 140
    window = bigedit.window_for((4000, 3000), (1000, 1000, 1240, 1240), 60, 60)
    assert (window.width, window.height) == (240 + 2 * (140 + 128),) * 2 == (776, 776)


def test_the_window_is_centred_on_the_marked_part_when_there_is_room():
    """The scene around the part is the same on both sides (to a pixel), so the model sees as much to its left as to its right, above as below."""
    for marked in [(1500, 1200, 2500, 1800), (1900, 1400, 1960, 1460), (1000, 800, 2001, 1700)]:
        window = bigedit.window_for((4000, 3000), marked, 8, 12)
        left, top, right, bottom = window.box
        assert abs((marked[0] - left) - (right - marked[2])) <= 1 and abs((marked[1] - top) - (bottom - marked[3])) <= 1, (marked, window.box)


def test_a_mask_on_a_coarser_grid_is_a_box_rounded_outward_never_inward(tmp_path):
    """The mask (299 x 199) is scaled to the picture (1500 x 1000) by a factor that is not a whole number: the marked box's left and top are rounded down and its right and bottom up, so the part the
    person painted is always inside the window and inside the box the edge is measured from (a box rounded inward would cut a sliver off the painted part)."""
    from math import ceil, floor
    mask = Image.new("L", (299, 199), 0)
    ImageDraw.Draw(mask).rectangle((120, 80, 180, 120), fill=255)  # the last pixel is included: the box is 120..181 by 80..121 as an exclusive end
    box = bigedit.marked_box(mask, (1500, 1000))
    assert box == (floor(120 * 1500 / 299), floor(80 * 1000 / 199), ceil(181 * 1500 / 299), ceil(121 * 1000 / 199)) == (602, 402, 909, 609)


def test_the_edge_blends_the_answer_in_beyond_the_line_and_fades_it_out(tmp_path):
    """The model's answer is kept `grow` pixels beyond the painted line (so no seam is left on the line) and fades to the original over `feather` more: next to the line the numbers ARE the
    answer's (all white here), far enough out they are the original's, and in between they are in between. A hard edge at the line itself would fail the first and the third."""
    path, original, info = master(tmp_path)
    mask_path = tmp_path / "mask.png"
    mask = Image.new("L", (W // 4, H // 4), 0)
    ImageDraw.Draw(mask).rectangle((100, 100, 199, 149), fill=255)  # a part 400 x 200 of the master's pixels, from (400, 400)
    mask.save(mask_path)
    answer_path = tmp_path / "answer.png"
    window, _ = bigedit.window_of(master=path, info=info, mask_path=mask_path, grow=8, feather=12)
    Image.new("RGB", (window.width, window.height), (255, 255, 255)).save(answer_path)
    out, preview = tmp_path / "out.tif", tmp_path / "out.png"
    bigedit.compose_master(path, info, mask_path, answer_path, 8, 12, out, preview)
    result = T.read_window(out, T.inspect_master(out), (0, 0, W, H))
    y = 500  # a row through the middle of the part
    assert (result[y, 396] == 65535).all(), "4 pixels left of the line: inside the grown edge, the answer's"
    middle = 400 - 8 - 6  # the middle of the fade: `grow` plus half the `feather` from the line
    assert (result[y, middle] != original[y, middle]).any() and (result[y, middle] != 65535).any(), "in the fade: neither the original's nor the answer's"
    assert (original[y, middle] < result[y, middle]).all() and (result[y, middle] < 65535).all(), "and between the two"
    assert (result[y, 400 - 8 - 12 - 8] == original[y, 400 - 8 - 12 - 8]).all(), "beyond the edge: the original's"


def test_a_window_at_an_edge_is_moved_not_shrunk():
    window = bigedit.window_for((W, H), (0, 0, 20, 20), 8, 12)
    assert window.box[0] == 0 and window.box[1] == 0
    assert window.width >= bigedit.WINDOW_MIN and window.height >= bigedit.WINDOW_MIN
    far = bigedit.window_for((W, H), (W - 20, H - 20, W, H), 8, 12)
    assert far.box[2] == W and far.box[3] == H and far.width >= bigedit.WINDOW_MIN


def test_a_picture_smaller_than_the_minimum_window_is_one_window():
    assert bigedit.window_for((500, 400), (200, 150, 220, 170), 8, 12).box == (0, 0, 500, 400)


def test_the_window_is_the_same_each_time_it_is_asked_for(tmp_path):
    path, _, info = master(tmp_path)
    mask = mask_file(tmp_path)
    assert bigedit.window_of(path, info, mask, 8, 12)[0] == bigedit.window_of(path, info, mask, 8, 12)[0]


# ---------------------------------------------------------------- the marked part inside the window
def test_the_part_inside_the_window_is_what_the_full_size_mask_would_have_put_there(tmp_path):
    mask_path = mask_file(tmp_path, ellipse=True)
    with Image.open(mask_path) as mask:
        mask.load()
    window = bigedit.window_for((W, H), bigedit.marked_box(mask, (W, H)), 8, 12)
    inside = np.asarray(bigedit.region_in_window(mask, (W, H), window)).astype(int)
    full = np.asarray(localedit.region_of(mask, (W, H)).crop(window.box)).astype(int)  # the way the studio makes it for any other picture
    assert inside.shape == full.shape
    assert (inside != full).mean() < 0.002  # the same, but for a rounding of a pixel here and there along the edge
    assert inside.sum() > 0


# ---------------------------------------------------------------- what the model is shown
@pytest.mark.parametrize("bits", [16, 8])
def test_the_model_is_shown_the_window_at_native_detail_with_the_part_outlined(tmp_path, bits):
    path, array, info = master(tmp_path, bits=bits, tile=(64, 64))
    mask = mask_file(tmp_path)
    out = tmp_path / "marked.png"
    window = bigedit.prepare_window(path, info, mask, 8, 12, out)
    marked = np.asarray(Image.open(out).convert("RGB"))
    assert marked.shape == (window.height, window.width, 3)  # the window's own size: not a miniature of the picture
    left, top, right, bottom = window.box
    expected = T.to_8bit(array[top:bottom, left:right])
    region = np.asarray(bigedit.window_of(path, info, mask, 8, 12)[1]) > 0
    assert np.array_equal(marked[region], expected[region])  # inside the part: the master's numbers, squeezed to 8 bits, nothing else
    ring = ~np.isclose(marked.astype(int), expected.astype(int)).all(axis=2)
    assert ring.any() and (marked[ring] == (255, 0, 0)).all()  # and the only other change is the red line
    assert not (ring & region).any()  # which is outside the part


# ---------------------------------------------------------------- putting the answer back
def answer_file(tmp_path, window, name="answer.png", scale=0.4):
    """An answer the way a model would give it: about its own size (the window scaled down), and different from the master in every pixel (here, inverted colours)."""
    size = (max(1, int(window.width * scale)), max(1, int(window.height * scale)))
    path = tmp_path / name
    Image.fromarray(random_picture(size[1], size[0], 3, 8, seed=11)).save(path)
    return path


@pytest.mark.parametrize("order", ["<", ">"])
@pytest.mark.parametrize("layout", [{}, {"rows_per_strip": 17}, {"tile": (64, 64)}])
def test_the_result_is_the_masters_own_numbers_everywhere_outside_the_marked_part_and_its_edge(tmp_path, layout, order):
    path, array, info = master(tmp_path, order=order, **layout)
    mask = mask_file(tmp_path)
    window, _ = bigedit.window_of(path, info, mask, 8, 12)
    answer = answer_file(tmp_path, window)
    out, preview = tmp_path / "result.tif", tmp_path / "result.png"
    bigedit.compose_master(path, info, mask, answer, 8, 12, out, preview)

    result = T.read_window(out, T.inspect_master(out), (0, 0, W, H))
    changed = (result != array).any(axis=2)
    assert changed.any()  # the marked part changed
    marked = bigedit.marked_box(Image.open(mask), (W, H))
    reach = localedit.reach_of(8, 12)
    ys, xs = np.nonzero(changed)
    assert xs.min() >= marked[0] - reach and xs.max() < marked[2] + reach and ys.min() >= marked[1] - reach and ys.max() < marked[3] + reach  # nothing beyond the edge, by one pixel
    assert np.array_equal(result[~changed], array[~changed])  # (and what did not change is, of course, the master's)
    middle = result[marked[1] + 10:marked[3] - 10, marked[0] + 10:marked[2] - 10]
    assert (middle != array[marked[1] + 10:marked[3] - 10, marked[0] + 10:marked[2] - 10]).any(axis=2).mean() > 0.95  # and the inside of the part is the model's


def test_the_file_is_the_masters_bytes_everywhere_but_the_pixels_it_changed_and_the_master_is_not_touched(tmp_path):
    path, array, info = master(tmp_path, tile=(64, 64))
    original_bytes = path.read_bytes()
    mask = mask_file(tmp_path)
    window, _ = bigedit.window_of(path, info, mask, 8, 12)
    out, preview = tmp_path / "result.tif", tmp_path / "result.png"
    bigedit.compose_master(path, info, mask, answer_file(tmp_path, window), 8, 12, out, preview)
    assert path.read_bytes() == original_bytes  # the master itself was never written to
    result = T.read_window(out, T.inspect_master(out), (0, 0, W, H))
    oracle = tmp_path / "oracle.tif"
    write_tiff(oracle, result, icc=FAKE_PROFILE, tile=(64, 64))
    assert out.read_bytes() == oracle.read_bytes()  # the file the result's pixels would have made: the profile, the XMP and every other tag are the master's
    assert T.inspect_master(out).profile == FAKE_PROFILE
    assert not list(tmp_path.glob("*.part"))  # no half-written file left


def test_an_eight_bit_master_is_kept_and_changed_the_same_way(tmp_path):
    path, array, info = master(tmp_path, bits=8, rows_per_strip=31)
    mask = mask_file(tmp_path)
    window, _ = bigedit.window_of(path, info, mask, 4, 6)
    out, preview = tmp_path / "result.tif", tmp_path / "result.png"
    bigedit.compose_master(path, info, mask, answer_file(tmp_path, window), 4, 6, out, preview)
    result = T.read_window(out, T.inspect_master(out), (0, 0, W, H))
    assert result.dtype == np.uint8 and (result != array).any()
    changed = (result != array).any(axis=2)
    assert changed.sum() < 0.1 * W * H


def test_the_preview_carries_the_profile_as_a_tag_and_shows_the_result(tmp_path):
    path, array, info = master(tmp_path)
    mask = mask_file(tmp_path)
    window, _ = bigedit.window_of(path, info, mask, 8, 12)
    out, preview = tmp_path / "result.tif", tmp_path / "result.png"
    bigedit.compose_master(path, info, mask, answer_file(tmp_path, window), 8, 12, out, preview)
    with Image.open(preview) as shown:
        assert shown.info["icc_profile"] == FAKE_PROFILE  # tagged, not converted
        assert shown.size == (W, H)  # smaller than 2048: its own size
        expected = Image.fromarray(np.ascontiguousarray(T.to_8bit(T.read_window(out, T.inspect_master(out), (0, 0, W, H)))), "RGB")
        assert np.array_equal(np.asarray(shown.convert("RGB")), np.asarray(expected))


def test_a_failure_leaves_no_result_and_no_half_written_file(tmp_path, monkeypatch):
    path, _, info = master(tmp_path)
    mask = mask_file(tmp_path)
    window, _ = bigedit.window_of(path, info, mask, 8, 12)
    answer = answer_file(tmp_path, window)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(T, "patch_window", broken)
    out, preview = tmp_path / "result.tif", tmp_path / "result.png"
    with pytest.raises(OSError):
        bigedit.compose_master(path, info, mask, answer, 8, 12, out, preview)
    assert not out.exists() and not preview.exists() and not list(tmp_path.glob("*.part"))


def test_a_large_picture_is_made_into_a_preview_of_the_page_size(tmp_path):
    big = tmp_path / "big.tif"
    array = random_picture(3000, 4500, 3, 16, seed=3)  # 13.5 MP: a miniature of the real thing
    write_tiff(big, array, icc=FAKE_PROFILE, rows_per_strip=64)
    info = T.inspect_master(big)
    preview = tmp_path / "preview.png"
    bigedit.save_preview(big, info, preview)
    with Image.open(preview) as shown:
        assert max(shown.size) <= bigedit.PREVIEW_LONG_SIDE and shown.size == (1500, 1000)  # 4500 / 2048 -> a factor of 3
        assert shown.info["icc_profile"] == FAKE_PROFILE
