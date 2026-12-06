"""A big TIFF kept as it was made, read and changed in place (DESIGN.md §49.2, criteria 531 to 538).

`studio/tiffmaster.py` finds a window's pixels in the file's own bytes, and changes only those. What these protect, in a person's terms:
  - **the file is never re-encoded**: a patched file is byte for byte the file that would have been written with the new pixels (the oracle below uses `tiff_support.write_tiff`, not the
    code under test), so the profile, the XMP, the EXIF and every other byte outside the window's pixels are exactly the original's, for strips and tiles, 8 and 16 bits, both byte orders;
  - **a file it cannot keep exactly is refused in words** (compressed, planar, rotated, floating point, cut short), never half-handled;
  - **nothing is converted**: 16 bits squeezed to 8 and back is exact, and a blend leaves every number the mask keeps bit for bit.
"""

from __future__ import annotations

import re

import numpy as np
import pytest
from PIL import Image
from tiff_support import random_picture, write_tiff

from studio import tiffmaster as T

FAKE_PROFILE = b"not really an ICC profile, but bytes the file must keep: " + bytes(range(200))

# the layouts a raw converter might use: (name, options of write_tiff)
LAYOUTS = [
    ("one strip", {}),
    ("strips of 7 rows (does not divide the height)", {"rows_per_strip": 7}),
    ("strips of 1 row", {"rows_per_strip": 1}),
    ("tiles of 16x16 (edge tiles padded)", {"tile": (16, 16)}),
    ("tiles of 32x16 (not square)", {"tile": (32, 16)}),
]
ORDERS = ["<", ">"]
H, W = 53, 71  # neither a multiple of any strip height or tile size, so every edge case is met


def make(tmp_path, name="a.tif", bits=16, samples=3, order="<", seed=0, shape=(H, W), **options):
    """A file and the array it holds."""
    array = random_picture(shape[0], shape[1], samples, bits, seed)
    path = tmp_path / name
    write_tiff(path, array, order=order, icc=FAKE_PROFILE, **options)
    return path, array


# ---------------------------------------------------------------- what the file is
@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("bits,samples", [(16, 3), (8, 3), (16, 4), (8, 4)])
@pytest.mark.parametrize("layout,options", LAYOUTS)
def test_inspect_says_what_the_file_is(tmp_path, layout, options, bits, samples, order):
    path, _ = make(tmp_path, bits=bits, samples=samples, order=order, **options)
    info = T.inspect_master(path)
    assert (info.width, info.height, info.bits, info.samples, info.byte_order) == (W, H, bits, samples, order)
    assert info.tiled == ("tile" in options)
    assert info.profile == FAKE_PROFILE  # the profile is kept as the file has it, bytes and all
    assert info.file_bytes == path.stat().st_size
    assert info.megapixels == pytest.approx(W * H / 1e6)
    assert info.dtype == np.dtype(f"{order}u2" if bits == 16 else "u1")


def test_a_file_with_no_profile_has_none(tmp_path):
    path = tmp_path / "plain.tif"
    write_tiff(path, random_picture(10, 12), icc=None)
    assert T.inspect_master(path).profile is None


def test_the_check_that_looks_at_the_tags_does_not_leave_pillows_size_guard_changed(tmp_path):
    path, _ = make(tmp_path)
    before = Image.MAX_IMAGE_PIXELS
    T.inspect_master(path)
    assert Image.MAX_IMAGE_PIXELS == before
    with pytest.raises(T.MasterRefused):
        T.inspect_master(make(tmp_path, "c.tif", compression=5)[0])
    assert Image.MAX_IMAGE_PIXELS == before  # also when it refused


# ---------------------------------------------------------------- what is refused, in words
@pytest.mark.parametrize("options,words", [
    ({"compression": 5}, "compressed (LZW)"),
    ({"compression": 8}, "compressed (Deflate"),
    ({"compression": 7}, "compressed (JPEG)"),
    ({"photometric": 1}, "Only RGB TIFFs"),
    ({"photometric": 5}, "Only RGB TIFFs"),
    ({"planar": 2}, "separate planes"),
    ({"orientation": 6}, "stored rotated"),
    ({"predictor": 2}, "predictor"),
    ({"sample_format": 3}, "floating point"),
    ({"bits_override": (12, 12, 12)}, "12/12/12 bits"),
    ({"bits_override": (16, 8, 8)}, "16/8/8 bits"),
])
def test_what_cannot_be_kept_exactly_is_refused_and_says_why(tmp_path, options, words):
    path = tmp_path / "x.tif"
    write_tiff(path, random_picture(20, 24), **options)
    with pytest.raises(T.MasterRefused, match=re.escape(words)):
        T.inspect_master(path)


def test_a_compressed_file_is_told_what_to_do(tmp_path):
    path = tmp_path / "x.tif"
    write_tiff(path, random_picture(20, 24), compression=5)
    with pytest.raises(T.MasterRefused, match="export it from your raw converter"):
        T.inspect_master(path)


@pytest.mark.filterwarnings("ignore:Corrupt EXIF")  # Pillow says so about the file that is cut short, which is the point of the test
def test_a_bigtiff_a_file_that_is_not_a_tiff_and_a_file_that_is_cut_short_are_refused(tmp_path):
    (tmp_path / "big.tif").write_bytes(b"II+\x00" + bytes(100))
    with pytest.raises(T.MasterRefused, match="BigTIFF"):
        T.inspect_master(tmp_path / "big.tif")
    (tmp_path / "nope.tif").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(100))
    with pytest.raises(T.MasterRefused, match="not a TIFF"):
        T.inspect_master(tmp_path / "nope.tif")
    path, _ = make(tmp_path)
    cut = tmp_path / "cut.tif"
    cut.write_bytes(path.read_bytes()[: path.stat().st_size // 2])  # the pixels run past the end, and the table of tags is gone
    with pytest.raises(T.MasterRefused):
        T.inspect_master(cut)


def test_strips_that_are_not_the_size_an_uncompressed_strip_must_be_are_refused(tmp_path):
    path, _ = make(tmp_path, rows_per_strip=7)
    data = bytearray(path.read_bytes())
    info = T.inspect_master(path)
    # lie about the first strip's byte count (the table of counts is a run of 4-byte numbers in the file: find it by value and change one)
    needle = int(info.counts[0]).to_bytes(4, "little")
    at = bytes(data).rfind(needle)
    data[at:at + 4] = (info.counts[0] - 2).to_bytes(4, "little")
    (tmp_path / "lie.tif").write_bytes(bytes(data))
    with pytest.raises(T.MasterRefused, match="not stored plainly|damaged"):
        T.inspect_master(tmp_path / "lie.tif")


def test_looks_like_tiff_by_its_first_bytes(tmp_path):
    assert T.looks_like_tiff(b"II*\x00....") and T.looks_like_tiff(b"MM\x00*....") and T.looks_like_tiff(b"II+\x00....")
    assert not T.looks_like_tiff(b"\x89PNG") and not T.looks_like_tiff(b"") and not T.looks_like_tiff(b"\xff\xd8\xff")


# ---------------------------------------------------------------- reading a window
BOXES = [(0, 0, W, H), (0, 0, 1, 1), (W - 1, H - 1, W, H), (3, 5, 40, 30), (16, 16, 32, 32), (15, 15, 33, 33), (0, 10, W, 11), (10, 0, 11, H), (60, 40, 71, 53), (1, 1, W - 1, H - 1)]


@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("bits,samples", [(16, 3), (8, 3), (16, 4)])
@pytest.mark.parametrize("layout,options", LAYOUTS)
def test_a_window_is_read_exactly_from_the_files_own_bytes(tmp_path, layout, options, bits, samples, order):
    path, array = make(tmp_path, bits=bits, samples=samples, order=order, **options)
    info = T.inspect_master(path)
    for left, top, right, bottom in BOXES:
        window = T.read_window(path, info, (left, top, right, bottom))
        assert window.shape == (bottom - top, right - left, samples)
        assert window.dtype.byteorder in ("=", "|")  # native, whatever the file's order, so the arithmetic on it is the plain kind
        assert np.array_equal(window, array[top:bottom, left:right]), (layout, (left, top, right, bottom))


def test_a_box_outside_the_picture_is_refused(tmp_path):
    path, _ = make(tmp_path)
    info = T.inspect_master(path)
    for box in [(0, 0, W + 1, H), (-1, 0, 5, 5), (5, 5, 5, 9), (0, 0, 0, 0), (9, 9, 4, 4)]:
        with pytest.raises(ValueError):
            T.read_window(path, info, box)


# ---------------------------------------------------------------- changing a window: and only it
@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("bits,samples", [(16, 3), (8, 3), (16, 4)])
@pytest.mark.parametrize("layout,options", LAYOUTS)
def test_a_patched_file_is_byte_for_byte_the_file_written_with_the_new_pixels(tmp_path, layout, options, bits, samples, order):
    for n, (left, top, right, bottom) in enumerate(BOXES):
        original, array = make(tmp_path, f"o{n}.tif", bits=bits, samples=samples, order=order, **options)
        copy = tmp_path / f"c{n}.tif"
        copy.write_bytes(original.read_bytes())
        info = T.inspect_master(original)
        new = random_picture(bottom - top, right - left, samples, bits, seed=100 + n)
        T.patch_window(copy, info, (left, top, right, bottom), new)

        expected = array.copy()
        expected[top:bottom, left:right, :3] = new[..., :3]  # a fourth sample (alpha) is not the window's to change
        oracle = tmp_path / f"e{n}.tif"
        write_tiff(oracle, expected, order=order, icc=FAKE_PROFILE, **options)
        assert copy.read_bytes() == oracle.read_bytes(), (layout, (left, top, right, bottom))  # the profile, the XMP, every tag and every other pixel: the same bytes
        assert original.read_bytes() == write_tiff_bytes(tmp_path, array, order, options, f"o2{n}.tif")  # and the original was not touched


def write_tiff_bytes(tmp_path, array, order, options, name):
    path = tmp_path / name
    write_tiff(path, array, order=order, icc=FAKE_PROFILE, **options)
    return path.read_bytes()


def test_only_the_windows_bytes_differ_and_nothing_else_in_the_file_moves(tmp_path):
    original, array = make(tmp_path, rows_per_strip=7)
    copy = tmp_path / "copy.tif"
    copy.write_bytes(original.read_bytes())
    info = T.inspect_master(original)
    box = (10, 8, 30, 20)
    T.patch_window(copy, info, box, np.zeros((12, 20, 3), dtype=np.uint16) + 12345)
    before, after = np.frombuffer(original.read_bytes(), np.uint8), np.frombuffer(copy.read_bytes(), np.uint8)
    assert before.shape == after.shape  # the file did not grow or shrink
    changed = int((before != after).sum())
    assert 0 < changed <= 12 * 20 * 3 * 2  # at most the window's bytes
    # every byte that differs lies inside a pixel of the window: rebuild the file from the changed array and compare
    expected = array.copy()
    expected[8:20, 10:30] = 12345
    write_tiff(tmp_path / "oracle.tif", expected, icc=FAKE_PROFILE, rows_per_strip=7)
    assert copy.read_bytes() == (tmp_path / "oracle.tif").read_bytes()


def test_patching_with_the_wrong_size_of_window_is_refused_and_changes_nothing(tmp_path):
    path, _ = make(tmp_path)
    info = T.inspect_master(path)
    before = path.read_bytes()
    with pytest.raises(ValueError):
        T.patch_window(path, info, (0, 0, 10, 10), np.zeros((9, 10, 3), dtype=np.uint16))
    with pytest.raises(ValueError):
        T.patch_window(path, info, (0, 0, 10, 10), np.zeros((10, 10, 2), dtype=np.uint16))
    assert path.read_bytes() == before


# ---------------------------------------------------------------- 8 bits and 16 bits, and the blend
def test_sixteen_bits_to_eight_and_back_is_exact_on_every_eight_bit_value():
    eight = np.arange(256, dtype=np.uint8).reshape(16, 16, 1).repeat(3, axis=2)
    sixteen = T.from_8bit(eight, 16)
    assert sixteen.dtype == np.uint16 and int(sixteen.max()) == 65535 and int(sixteen[0, 1, 0]) == 257
    assert np.array_equal(T.to_8bit(sixteen), eight)
    assert T.from_8bit(eight, 8) is eight and T.to_8bit(eight) is eight  # an 8-bit file is not changed by either


def test_squeezing_to_eight_bits_rounds_to_the_nearest():
    values = np.array([[[0, 128, 129]], [[32767, 32768, 65535]]], dtype=np.uint16)  # 128/257 = 0.498 -> 0, 129/257 = 0.502 -> 1, 32768/257 = 127.5 -> 128
    squeezed = T.to_8bit(values)
    assert squeezed.reshape(-1).tolist() == [0, 0, 1, 127, 128, 255]


@pytest.mark.parametrize("bits", [16, 8])
def test_the_blend_keeps_every_number_the_mask_keeps_and_takes_every_number_it_gives(bits):
    original = random_picture(40, 50, 3, bits, seed=1)
    answer = random_picture(40, 50, 3, 8, seed=2)
    alpha = np.zeros((40, 50), dtype=np.uint8)
    alpha[10:20, 10:20] = 255
    alpha[25:30, 5:45] = np.arange(40, dtype=np.uint8)[None, :] * 6  # a ramp, 0 to 234
    blended = T.blend(original, answer, alpha, bits)
    assert blended.dtype == original.dtype and blended.shape == original.shape
    keep = alpha == 0
    assert np.array_equal(blended[keep], original[keep])  # bit for bit
    full = alpha == 255
    assert np.array_equal(blended[full], T.from_8bit(answer, bits)[full])  # and the answer's, exactly
    partial = ~keep & ~full
    low, high = np.minimum(original[partial], T.from_8bit(answer, bits)[partial]), np.maximum(original[partial], T.from_8bit(answer, bits)[partial])
    assert ((blended[partial] >= low) & (blended[partial] <= high)).all()  # between the two, never outside


def test_the_server_does_not_load_numpy_until_a_tiff_is_worked_on():
    """DESIGN.md §28.3 (criterion 101) keeps the API process light, and numpy is on its list of what it must not import. The TIFF modules are imported by the server at start-up, so they import
    numpy only inside the functions that use it: a server that never sees a TIFF never loads it, and one that does loads it at the first pixel it reads."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    root = str(Path(__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": root}
    start = subprocess.run([sys.executable, "-c", "import studio.api, studio.jobs, studio.inputs, studio.tiffmaster, studio.bigedit, sys; sys.exit(1 if 'numpy' in sys.modules else 0)"],
                           env=env, capture_output=True, text=True)
    assert start.returncode == 0, start.stderr or "numpy was imported when the server's modules were"
    used = subprocess.run([sys.executable, "-c", "import sys; from studio import tiffmaster as T; import numpy; T.to_8bit(numpy.zeros((1, 1, 3), dtype='<u2')); sys.exit(0 if 'numpy' in sys.modules else 1)"],
                          env=env, capture_output=True, text=True)
    assert used.returncode == 0, used.stderr


@pytest.mark.parametrize("bits", [8, 16])
def test_the_blend_rounds_to_the_nearest_number_checked_against_exact_fractions(bits):
    """In between 0 and 255 the new number is the weighted mean, rounded to the NEAREST whole number (not down): checked on every alpha and a spread of numbers against the same mean worked out
    with exact fractions, which share no code with the blend. A mix that is 99.6% the original must still be the original number, not one below it."""
    from fractions import Fraction
    top = (1 << bits) - 1
    rng = np.random.default_rng(11)
    original = rng.integers(0, top + 1, (16, 256, 3), dtype=np.uint16 if bits == 16 else np.uint8)
    answer = rng.integers(0, 256, (16, 256, 3), dtype=np.uint8)
    alpha = np.tile(np.arange(256, dtype=np.uint8), (16, 1))
    got = T.blend(original, answer, alpha, bits)
    scale = 257 if bits == 16 else 1
    for y in range(0, 16, 5):
        for x in range(256):
            for c in range(3):
                a = int(alpha[y, x])
                mean = (Fraction(int(original[y, x, c])) * (255 - a) + Fraction(int(answer[y, x, c]) * scale) * a) / 255
                assert int(got[y, x, c]) == int(mean + Fraction(1, 2)), (y, x, c, a)  # (the mean is never negative, so the integer part of mean + 1/2 is rounding to nearest)


def test_the_blend_passes_a_fourth_sample_through_untouched():
    original = random_picture(10, 12, 4, 16, seed=3)
    blended = T.blend(original, random_picture(10, 12, 3, 8, seed=4), np.full((10, 12), 255, dtype=np.uint8), 16)
    assert np.array_equal(blended[..., 3], original[..., 3])
    assert not np.array_equal(blended[..., :3], original[..., :3])


def test_the_blend_does_not_change_the_array_it_was_given():
    original = random_picture(10, 12, 3, 16, seed=5)
    kept = original.copy()
    T.blend(original, random_picture(10, 12, 3, 8, seed=6), np.full((10, 12), 128, dtype=np.uint8), 16)
    assert np.array_equal(original, kept)


# ---------------------------------------------------------------- the preview
@pytest.mark.parametrize("layout,options", LAYOUTS)
def test_the_preview_is_the_picture_averaged_down_and_its_bands_join_without_a_seam(tmp_path, layout, options):
    path, array = make(tmp_path, shape=(250, 330), **options)
    info = T.inspect_master(path)
    preview = T.make_preview(path, info, long_side=100)  # a factor of 4 (330 / 100, rounded up)
    expected = Image.fromarray(np.ascontiguousarray(T.to_8bit(array)), "RGB").reduce(4)  # the whole picture at once, with no bands
    assert preview.size == expected.size == (83, 63)
    assert np.array_equal(np.asarray(preview), np.asarray(expected)), layout


def test_a_small_picture_is_its_own_preview(tmp_path):
    path, array = make(tmp_path, shape=(30, 40))
    preview = T.make_preview(path, T.inspect_master(path), long_side=2048)
    assert preview.size == (40, 30) and np.array_equal(np.asarray(preview), T.to_8bit(array))


def test_a_preview_of_a_four_sample_file_is_rgb(tmp_path):
    path, _ = make(tmp_path, samples=4, shape=(20, 30))
    assert T.make_preview(path, T.inspect_master(path)).mode == "RGB"
