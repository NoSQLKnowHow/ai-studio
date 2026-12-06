"""Local edits: change one marked region of a picture and leave the rest exactly as it was (DESIGN.md §48).

An ordinary edit gives the model the whole picture and trusts it to change only what the words say. A LOCAL edit takes that trust away: the person marks a region (the page's mask editor),
the model is shown the picture with the region outlined in red and asked to change only what is inside, and then **the studio puts the model's answer back over the original through
the mask**, so that whatever the model did outside the region is thrown away. The guarantee is therefore the studio's own and does not depend on the model behaving:

    outside the marked region, widened by the edge (`grow` and `feather`) on every side, the picture is the original's own pixels, byte for byte.

What stays unknown until the Spark has seen it is only the other half: whether the model, told to change the region, makes something good INSIDE it (DESIGN.md §48.11).

This module is pure Pillow (no numpy, no model, no database): it is handed pictures and numbers and gives pictures back, so every rule is a test in `tests/test_localedit.py`.

Three pictures are involved, all the size of the picture being edited (the BASE):
  * the REGION: black and white, white where the person marked (the page sends it at any size of the same shape; it is scaled and cut at half grey here);
  * the MARKED picture the model is sent: the base with a red line drawn just OUTSIDE the region (the picture inside the line is untouched, so the model can see what it is to change);
  * the ALPHA: how much of the model's answer to use at each pixel: 255 (all of it) inside the region and `grow` pixels beyond it (so that the model's drawing reaches past the line and no
    seam is left on it), falling to 0 over the next `feather` pixels (a soft edge, so that the change blends in), and 0 everywhere else.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageFilter
from PIL.PngImagePlugin import PngInfo

GROW_MAX = 64  # the most `grow` and `feather` may be, in pixels of the picture being edited
FEATHER_MAX = 64
BIG_EDGE_DIVISOR = 16  # on a big TIFF master (DESIGN.md §49.5) the edge may be up to this fraction of the picture's long side: 64 pixels are a hair on a picture a hundred megapixels big
EDGE_CAP = 1024  # and never more than this, whatever the picture's size (it is also the most the request is allowed to say, before the picture it is for is known)
GROW_DEFAULT = 8  # a seam between the model's drawing and the original is the commonest flaw of an edit through a mask: this much of the model's work is kept beyond the marked line
FEATHER_DEFAULT = 12
SHAPE_TOLERANCE = 0.01  # the mask must have the picture's shape (width divided by height) to within this much, or it was made for another picture
RED = (255, 0, 0)

# The size of a pixel's blur that corresponds to a reach: `ImageFilter.GaussianBlur` is three box blurs, whose support is about three times the radius, and a pixel with any of the region's
# weight left (at least 1 of 255) is counted as grown into. The 2.4 was measured: for a straight edge "grow" then comes out at the number of pixels it says, or a pixel or three more (the test measures it).
_GROW_SIGMA = 1 / 2.4


class MaskError(ValueError):
    """The mask cannot be used for this picture; the message says why, in words the page can show."""


@dataclass(frozen=True)
class LocalEdit:
    """How a local edit is done: which picture of the edit is edited (`base`, 1-based, the position "image N" names), and the edge."""

    base: int
    grow: int = GROW_DEFAULT
    feather: int = FEATHER_DEFAULT


def region_of(mask: Image.Image, size: tuple[int, int]) -> Image.Image:
    """The region as a black and white picture of `size`: the mask in greys (a coloured or transparent mask is read by its brightness; a mask that is transparent where it is not marked is
    read as black there), scaled to `size` if it is another size, and cut at half grey, so that white means "edit here" and nothing else exists. Raises `MaskError` for a mask of another
    shape than the picture (it was made for a different picture) or one with nothing marked."""
    width, height = size
    if abs((mask.width / mask.height) / (width / height) - 1) > SHAPE_TOLERANCE:
        raise MaskError(f"The mask is {mask.width}×{mask.height} and the picture is {width}×{height}: they are not the same shape, so the mask was made for another picture.")
    grey = brightness(mask)
    if grey.size != size:
        grey = grey.resize(size, Image.Resampling.BILINEAR)  # bilinear then cut: an edge made at a smaller size stays smooth when it is scaled up
    region = grey.point(lambda value: 255 if value >= 128 else 0)
    if region.getbbox() is None:
        raise MaskError("Nothing is marked: paint the part of the picture that should change.")
    return region


def brightness(image: Image.Image) -> Image.Image:
    """A mask picture in greys: what a person sees. Transparency counts as black (an unmarked part of a mask drawn on a clear layer)."""
    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        grey = rgba.convert("L")
        return ImageChops.multiply(grey, rgba.getchannel("A"))
    return image.convert("L")


def _blur(image: Image.Image, sigma: float) -> Image.Image:
    return image if sigma <= 0 else image.filter(ImageFilter.GaussianBlur(sigma))


def grown(region: Image.Image, pixels: int) -> Image.Image:
    """The region made bigger by about `pixels` on every side: blurred, then every pixel the blur reached at all (1 of 255 or more) counts. Zero returns the region itself."""
    if pixels <= 0:
        return region
    return _blur(region, pixels * _GROW_SIGMA).point(lambda value: 255 if value >= 1 else 0)


def alpha_of(region: Image.Image, grow: int, feather: int) -> Image.Image:
    """How much of the model's answer to use at each pixel (255 all of it, 0 none): all of it inside the region and `grow` pixels beyond, then fading to nothing over the next `feather`.
    The fade is a blur of the region grown to the middle of the fade, with a blur a sixth of the fade wide, which is a full fade in three of those on each side of that line."""
    if feather <= 0:
        return grown(region, grow)
    return _blur(grown(region, round(grow + feather / 2) + 1), feather / 6)


def edge_limit(size: tuple[int, int], master: bool = False) -> int:
    """The most `grow` and `feather` may each be for a picture of this size: `GROW_MAX` for an ordinary picture; for a big TIFF master a `BIG_EDGE_DIVISOR`th of its long side, never less
    than `GROW_MAX` and never more than `EDGE_CAP`."""
    if not master:
        return GROW_MAX
    return max(GROW_MAX, min(EDGE_CAP, max(size) // BIG_EDGE_DIVISOR))


def reach_of(grow: int, feather: int) -> int:
    """How far from the marked region the answer can reach, as a safe upper bound in pixels: the guarantee of the module is about this distance (the grown line's overshoot of up to 15%,
    the fade's half width and the blur's, and a few pixels for the rounding of the filters)."""
    if feather > 0:
        return int(1.15 * (grow + feather / 2 + 1) + feather / 2 + 6)
    return int(1.15 * grow) + 2 if grow > 0 else 0


def marked_picture(base: Image.Image, region: Image.Image, line: Optional[int] = None) -> Image.Image:
    """The picture the model is sent: the base with a red line drawn just OUTSIDE the region, `line` pixels wide (by default a little more than a quarter of a percent of the long side, at
    least 3), so the inside of the region, which the model is to change, is the picture's own. The base's transparency is kept."""
    width = line if line is not None else max(3, round(max(base.size) / 250))
    ring = ImageChops.subtract(grown(region, width), region)  # what is within `width` of the region and not in it
    base = base.convert("RGBA") if "A" in base.getbands() else base.convert("RGB")
    paint = Image.new(base.mode, base.size, RED + ((255,) if base.mode == "RGBA" else ()))
    marked = Image.composite(paint, base, ring)
    if base.mode == "RGBA":  # the line is opaque even where the picture was clear
        marked.putalpha(ImageChops.lighter(base.getchannel("A"), ring))
    return marked


def compose(original: Image.Image, answer: Image.Image, region: Image.Image, grow: int, feather: int) -> Image.Image:
    """The edited picture: `answer` (what the model made) where the alpha says, the `original` everywhere else. The answer is scaled to the original's size first when it is another size
    (the model works at its own, and the original is the one whose pixels are kept). Both are RGB, or RGBA when either has transparency."""
    both_alpha = "A" in original.getbands() or "A" in answer.getbands()
    mode = "RGBA" if both_alpha else "RGB"
    original = original.convert(mode)
    answer = answer.convert(mode)
    if answer.size != original.size:
        answer = answer.resize(original.size, Image.Resampling.LANCZOS)
    return Image.composite(answer, original, alpha_of(region, grow, feather))


def words_with_hint(words: str, hint: str) -> str:
    """The words a local edit sends the model: the person's words, then the sentence that says what the red line means (nothing added when the hint is empty)."""
    words = words.strip()
    if not hint:
        return words
    return f"{words} {hint}" if words[-1:] in (".", "!", "?") else f"{words}. {hint}"


def changed_box(original: Image.Image, edited: Image.Image) -> Optional[tuple[int, int, int, int]]:
    """The box of pixels that differ between two pictures of one size, in any channel (transparency too), or None when they are the same: the test of the guarantee, and what a card could
    say of an edit. (`getbbox` of a picture with transparency looks at the transparency alone, so each channel's difference is taken and the largest of them is looked at.)"""
    difference = ImageChops.difference(original.convert("RGBA"), edited.convert("RGBA"))
    largest = difference.getchannel(0)
    for channel in range(1, 4):
        largest = ImageChops.lighter(largest, difference.getchannel(channel))
    return largest.getbbox()


# ---------------------------------------------------------------- the same, on files (what the job manager calls)
def check_mask(mask: Image.Image, size: tuple[int, int]) -> None:
    """The checks of `region_of` (the shape, and something marked) made on the mask's own grid, without making the region at the picture's size: for a picture of a hundred megapixels that
    would be a hundred-megabyte image made only to be looked at. A mask that is larger than the picture is scaled down to it first, as `region_of` would (a thin mark can vanish), so that
    the answer is the same one."""
    width, height = size
    if abs((mask.width / mask.height) / (width / height) - 1) > SHAPE_TOLERANCE:
        raise MaskError(f"The mask is {mask.width}×{mask.height} and the picture is {width}×{height}: they are not the same shape, so the mask was made for another picture.")
    grey = brightness(mask)
    if grey.width > width or grey.height > height:
        grey = grey.resize(size, Image.Resampling.BILINEAR)
    if grey.point(lambda value: 255 if value >= 128 else 0).getbbox() is None:
        raise MaskError("Nothing is marked: paint the part of the picture that should change.")


def check_mask_file(mask_path: Path, base_size: tuple[int, int]) -> None:
    """Refuse, in words, a mask that cannot be used for a picture of `base_size` (another shape, or nothing marked). Called when the run is queued, so that the person is told then and not
    after waiting in the queue."""
    with Image.open(mask_path) as mask:
        check_mask(mask, base_size)


def prepare_marked_file(base_path: Path, mask_path: Path, out_path: Path) -> None:
    """Write the picture the model is sent (`marked_picture`) to `out_path`, as a PNG: the base with the red line, made from the base and the mask files the run owns."""
    with Image.open(base_path) as base, Image.open(mask_path) as mask:
        base.load()
        marked_picture(base, region_of(mask, base.size)).save(out_path, "PNG")


def compose_file(original_path: Path, mask_path: Path, answer_path: Path, grow: int, feather: int) -> None:
    """Replace the model's answer (`answer_path`, a PNG the worker wrote) with the edited picture: the original everywhere but the marked region and its edge (`compose`). The file is
    written beside the answer and moved over it, so that a failure leaves the answer, not half a picture. **What the worker wrote into the file about the run (its words, seed, size) is kept**,
    with a line saying the edge it was composed with: a picture file says what made it (DESIGN.md §48.4)."""
    with Image.open(original_path) as original, Image.open(mask_path) as mask, Image.open(answer_path) as answer:
        original.load()
        answer.load()
        edited = compose(original, answer, region_of(mask, original.size), grow, feather)
        info = PngInfo()
        for key, value in getattr(answer, "text", {}).items():
            info.add_text(key, str(value))
        info.add_text("local_edit", f"grow={grow} feather={feather}")
        profile = answer.info.get("icc_profile")
    scratch = answer_path.with_name(answer_path.name + ".composing.png")
    try:
        edited.save(scratch, "PNG", pnginfo=info, **({"icc_profile": profile} if profile else {}))
        scratch.replace(answer_path)
    finally:
        scratch.unlink(missing_ok=True)
