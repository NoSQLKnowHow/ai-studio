"""Local edits, the picture rules (DESIGN.md §48.3, criteria 513 to 517): the marked region, the picture the model is sent, and putting the model's answer back through the mask.

`studio/localedit.py` is pure Pillow, so everything here is checked on real pixels with no server. What these protect, in a person's terms:
  - **the guarantee**: whatever the model does outside the marked region (here: an answer that is DIFFERENT in every pixel, which is the worst a model can do), the edited picture is the
    original's own pixels, byte for byte, beyond the edge. A leak of one pixel fails the test;
  - **the region is what the person marked**: a mask made at another size is scaled and cut at half grey, a mask of another SHAPE is refused (it was made for a different picture), and an
    empty mask is refused in words;
  - **the model is shown where to change and nothing else is touched**: the red line is OUTSIDE the region, so the inside of the region is the picture's own.
"""

from __future__ import annotations

import random

import pytest
from PIL import Image, ImageChops, ImageDraw
from PIL.PngImagePlugin import PngInfo

from studio.localedit import (FEATHER_DEFAULT, GROW_DEFAULT, MaskError, alpha_of, changed_box, compose, compose_file, grown, marked_picture, reach_of, region_of)

SIZE = (200, 120)


def picture(size=SIZE, seed=1, alpha=False) -> Image.Image:
    """A picture in which no two neighbouring pixels are alike, so that a changed pixel anywhere is seen."""
    rng = random.Random(seed)
    mode = "RGBA" if alpha else "RGB"
    image = Image.new(mode, size)
    image.putdata([tuple(rng.randrange(256) for _ in mode) for _ in range(size[0] * size[1])])
    return image


def inverse(image: Image.Image) -> Image.Image:
    """A picture different from `image` in EVERY pixel and every channel (255 minus each value, never equal unless the value was 127.5)."""
    return ImageChops.invert(image) if image.mode == "RGB" else Image.merge("RGBA", [ImageChops.invert(c) for c in image.split()])


def mask_of(shapes, size=SIZE) -> Image.Image:
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    for kind, box in shapes:
        (draw.ellipse if kind == "circle" else draw.rectangle)(box, fill=255)
    return mask


def box_grown(box, pixels, size=SIZE):
    left, top, right, bottom = box
    return (max(0, left - pixels), max(0, top - pixels), min(size[0], right + pixels), min(size[1], bottom + pixels))


def inside(inner, outer) -> bool:
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


# ---------------------------------------------------------------- the region
def test_the_region_is_black_and_white_cut_at_half_grey():
    soft = Image.new("L", SIZE, 0)
    soft.paste(127, (0, 0, 100, 120))  # just under half: not marked
    soft.paste(128, (100, 0, 200, 120))  # half: marked
    region = region_of(soft, SIZE)
    assert set(region.tobytes()) == {0, 255}
    assert region.getpixel((50, 60)) == 0 and region.getpixel((150, 60)) == 255


def test_a_mask_made_at_another_size_of_the_same_shape_is_scaled_to_the_picture():
    small = mask_of([("rect", (10, 6, 49, 29))], size=(50, 30))  # a quarter of the picture's size
    region = region_of(small, SIZE)
    assert region.size == SIZE and region.getbbox() is not None
    box = region.getbbox()
    assert abs(box[0] - 40) <= 4 and abs(box[1] - 24) <= 4 and abs(box[2] - 200) <= 4 and abs(box[3] - 120) <= 4  # the marked box, four times as large (to within the edge's blur)
    assert set(region.tobytes()) == {0, 255}


def test_a_mask_of_another_shape_was_made_for_another_picture_and_is_refused_in_words():
    with pytest.raises(MaskError, match=r"not the same shape"):
        region_of(mask_of([("rect", (1, 1, 20, 20))], size=(100, 100)), SIZE)
    region_of(mask_of([("rect", (1, 1, 20, 20))], size=(100, 60)), SIZE)  # 100x60 is 200x120's shape: fine
    region_of(mask_of([("rect", (1, 1, 20, 20))], size=(100, 60)), (200, 121))  # within the 1% of shape: fine (a picture is never exactly a multiple)


def test_an_empty_mask_is_refused_in_words():
    with pytest.raises(MaskError, match="Nothing is marked"):
        region_of(Image.new("L", SIZE, 0), SIZE)


def test_a_mask_is_read_as_a_person_sees_it_colours_by_brightness_and_clear_parts_as_black():
    colour = Image.new("RGB", SIZE, (0, 0, 0))
    colour.paste((255, 255, 255), (0, 0, 50, 50))
    colour.paste((255, 0, 0), (60, 0, 110, 50))  # red is about 30% bright: not marked
    region = region_of(colour, SIZE)
    assert region.getpixel((10, 10)) == 255 and region.getpixel((70, 10)) == 0
    clear = Image.new("RGBA", SIZE, (255, 255, 255, 0))  # a mask drawn on a clear layer: white but transparent is NOT marked
    clear.paste((255, 255, 255, 255), (0, 0, 40, 40))
    region = region_of(clear, SIZE)
    assert region.getpixel((10, 10)) == 255 and region.getpixel((100, 100)) == 0


# ---------------------------------------------------------------- the edge
def test_grown_is_the_region_bigger_by_about_what_was_asked_and_zero_is_no_change():
    region = mask_of([("rect", (80, 0, 200, 120))])  # a straight edge at x = 80
    assert grown(region, 0) is region
    for pixels in (4, 8, 16):
        edge = grown(region, pixels)
        leftmost = min(x for x in range(200) if edge.getpixel((x, 60)) == 255)
        assert pixels <= 80 - leftmost <= round(pixels * 1.15) + 1, (pixels, 80 - leftmost)  # at least what was asked, and not much more (measured: 1.07 times at most)


def test_the_alpha_is_full_strength_over_the_marked_region_and_grow_pixels_beyond_it_and_nothing_far_from_it():
    region = mask_of([("circle", (70, 30, 130, 90))])
    alpha = alpha_of(region, GROW_DEFAULT, FEATHER_DEFAULT)
    assert all(alpha.getpixel((x, y)) == 255 for x in range(60, 140) for y in range(20, 100) if region.getpixel((x, y)) == 255)  # every marked pixel: all of the answer
    hard = grown(region, GROW_DEFAULT)
    assert all(alpha.getpixel((x, y)) >= 250 for x in range(200) for y in range(120) if hard.getpixel((x, y)) == 255)  # and as far beyond as `grow` says
    assert alpha.getpixel((5, 5)) == 0 and alpha.getpixel((195, 115)) == 0
    row = [alpha.getpixel((x, 60)) for x in range(100, 200)]  # from the middle of the circle to the right edge of the picture
    assert row == sorted(row, reverse=True)  # it only ever falls away, with no ring or bump
    assert any(0 < value < 255 for value in row)  # and falls through the greys (a soft edge), not in one step


def test_without_a_grow_or_a_feather_the_alpha_is_the_region_exactly():
    region = mask_of([("circle", (70, 30, 130, 90)), ("rect", (10, 100, 40, 110))])
    assert alpha_of(region, 0, 0).tobytes() == region.tobytes()


# ---------------------------------------------------------------- the guarantee
@pytest.mark.parametrize("seed", range(40))
def test_whatever_the_answer_does_the_picture_outside_the_marked_region_and_its_edge_is_the_originals_own_pixels(seed):
    rng = random.Random(seed)
    original, answer = picture(seed=seed), None
    answer = inverse(original)  # different from the original in every pixel
    shapes = []
    for _ in range(rng.randint(1, 3)):
        left, top = rng.randrange(0, 150), rng.randrange(0, 80)
        box = (left, top, left + rng.randint(3, 45), top + rng.randint(3, 35))
        shapes.append((rng.choice(["circle", "rect"]), box))
    grow, feather = rng.choice([(0, 0), (0, 8), (4, 0), (8, 12), (16, 16), (32, 24)])
    region = region_of(mask_of(shapes), SIZE)
    edited = compose(original, answer, region, grow, feather)
    assert edited.size == SIZE and edited.mode == "RGB"
    leak = changed_box(original, edited)
    assert leak is not None  # the region did change
    reach = reach_of(grow, feather)
    assert inside(leak, box_grown(region.getbbox(), reach)), (shapes, grow, feather, leak, region.getbbox(), reach)  # nothing beyond the edge changed, by one pixel
    # and the marked region is the answer's, wherever the alpha is full
    alpha = alpha_of(region, grow, feather)
    for x in range(0, 200, 7):
        for y in range(0, 120, 5):
            if alpha.getpixel((x, y)) == 255:
                assert edited.getpixel((x, y)) == answer.getpixel((x, y))
            elif alpha.getpixel((x, y)) == 0:
                assert edited.getpixel((x, y)) == original.getpixel((x, y))


def test_with_no_edge_exactly_the_marked_pixels_are_the_answers_and_every_other_pixel_is_the_originals():
    original = picture(seed=3)
    answer = inverse(original)
    region = region_of(mask_of([("circle", (60, 20, 120, 80))]), SIZE)
    edited = compose(original, answer, region, 0, 0)
    for x in range(200):
        for y in range(120):
            expected = answer if region.getpixel((x, y)) == 255 else original
            assert edited.getpixel((x, y)) == expected.getpixel((x, y))


def test_an_answer_of_another_size_is_scaled_to_the_originals_and_the_originals_pixels_are_still_kept():
    original = picture(seed=4)
    answer = inverse(original).resize((100, 60), Image.Resampling.LANCZOS)  # the model worked at half the size
    region = region_of(mask_of([("rect", (80, 40, 140, 90))]), SIZE)
    edited = compose(original, answer, region, 8, 12)
    assert edited.size == SIZE  # the original's size is the result's size
    assert inside(changed_box(original, edited), box_grown(region.getbbox(), reach_of(8, 12)))
    assert edited.getpixel((110, 60)) != original.getpixel((110, 60))  # and the region has the answer in it


def test_a_picture_with_transparency_keeps_it_outside_the_region_and_the_result_has_transparency():
    original = picture(seed=5, alpha=True)
    answer = inverse(original)
    region = region_of(mask_of([("rect", (80, 40, 140, 90))]), SIZE)
    edited = compose(original, answer, region, 8, 12)
    assert edited.mode == "RGBA"
    assert inside(changed_box(original, edited), box_grown(region.getbbox(), reach_of(8, 12)))
    assert edited.getpixel((5, 5)) == original.getpixel((5, 5))  # alpha included
    flat = compose(picture(seed=5), answer, region, 8, 12)  # an original without transparency and an answer with it: made with it (the answer's)
    assert flat.mode == "RGBA"


def test_the_answer_is_not_used_where_the_mask_is_black_even_when_the_model_changed_the_whole_picture():
    original = picture(seed=6)
    region = region_of(mask_of([("rect", (0, 0, 20, 20))]), SIZE)
    edited = compose(original, Image.new("RGB", SIZE, (1, 2, 3)), region, 4, 4)  # an answer that is one flat colour
    far = [(x, y) for x in range(60, 200, 13) for y in range(40, 120, 11)]
    assert all(edited.getpixel(p) == original.getpixel(p) for p in far)
    assert edited.getpixel((5, 5)) == (1, 2, 3)


# ---------------------------------------------------------------- the picture the model is sent
def test_the_model_is_sent_the_picture_with_a_red_line_outside_the_region_and_the_inside_is_untouched():
    base = picture(seed=7)
    region = region_of(mask_of([("rect", (70, 30, 130, 90))]), SIZE)
    marked = marked_picture(base, region, line=4)
    assert marked.mode == "RGB" and marked.size == SIZE
    assert all(marked.getpixel((x, y)) == base.getpixel((x, y)) for x in range(70, 130) for y in range(30, 90))  # inside: the picture's own pixels
    assert marked.getpixel((68, 60)) == (255, 0, 0)  # the line is just outside the left edge
    assert marked.getpixel((30, 60)) == base.getpixel((30, 60))  # and far from the region nothing is drawn
    box = changed_box(base, marked)
    assert inside(box, box_grown(region.getbbox(), 8))  # the line is at most as wide as it was asked to be, near the region


def test_the_line_is_a_little_wider_for_a_larger_picture_and_never_thinner_than_three_pixels():
    small = marked_picture(Image.new("RGB", (200, 120), (10, 10, 10)), region_of(mask_of([("rect", (80, 40, 120, 80))]), SIZE))
    assert [small.getpixel((x, 60)) == (255, 0, 0) for x in (76, 77, 78, 79, 80)] == [False, True, True, True, False]  # 3 pixels, just outside the edge at x = 80
    big_size = (2500, 1500)
    big_region = region_of(mask_of([("rect", (1000, 500, 1500, 1000))], size=big_size), big_size)
    big = marked_picture(Image.new("RGB", big_size, (10, 10, 10)), big_region)
    red = [x for x in range(900, 1010) if big.getpixel((x, 700)) == (255, 0, 0)]
    assert red[-1] == 999 and 10 <= len(red) <= 12  # round(2500 / 250) = 10 pixels wide at least (the grown line can be a pixel wider), just outside the edge at x = 1000


def test_a_clear_picture_keeps_its_transparency_and_the_line_is_solid():
    base = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    region = region_of(mask_of([("rect", (70, 30, 130, 90))]), SIZE)
    marked = marked_picture(base, region, line=4)
    assert marked.mode == "RGBA"
    assert marked.getpixel((68, 60)) == (255, 0, 0, 255) and marked.getpixel((10, 10)) == (0, 0, 0, 0)


# ---------------------------------------------------------------- the files
def test_the_composed_file_keeps_what_the_worker_wrote_about_the_run_and_says_how_it_was_composed(tmp_path):
    original, answer, mask = tmp_path / "original.png", tmp_path / "answer.png", tmp_path / "mask.png"
    picture().save(original)
    info = PngInfo()
    info.add_text("prompt", "make it gold")
    info.add_text("seed", "42")
    inverse(picture()).save(answer, pnginfo=info)
    mask_of([("rect", (60, 30, 120, 90))]).save(mask)
    compose_file(original, mask, answer, 8, 12)
    with Image.open(answer) as edited:
        assert edited.size == SIZE and edited.format == "PNG"
        assert edited.text["prompt"] == "make it gold" and edited.text["seed"] == "42"  # the picture file still says what made it
        assert edited.text["local_edit"] == "grow=8 feather=12"
        assert inside(changed_box(picture(), edited), box_grown((60, 30, 121, 91), reach_of(8, 12)))
    assert sorted(path.name for path in tmp_path.iterdir()) == ["answer.png", "mask.png", "original.png"]  # no scratch file is left


def test_a_failure_while_composing_leaves_the_answer_as_it_was_and_no_scratch_file(tmp_path):
    original, answer, mask = tmp_path / "original.png", tmp_path / "answer.png", tmp_path / "mask.png"
    picture().save(original)
    inverse(picture()).save(answer)
    before = answer.read_bytes()
    Image.new("L", (100, 100), 255).save(mask)  # the wrong shape for the picture
    with pytest.raises(MaskError):
        compose_file(original, mask, answer, 8, 12)
    assert answer.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["answer.png", "mask.png", "original.png"]
