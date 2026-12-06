"""A local edit on a big TIFF: the model works on a WINDOW, and the window goes back into a copy of the file (DESIGN.md §49.3).

A local edit on an ordinary picture (`localedit.py`) shows the model the whole picture and composes the answer over the whole of it. For a hundred-megapixel master that would show the
model a one-megapixel miniature and stretch its answer fifty-fold over the original. So here:

  1. **The window.** The marked part's box, widened by the edge (`localedit.reach_of`) and by some context the model can see (half the marked part's size, at least `CONTEXT_MIN` pixels),
     and made at least `WINDOW_MIN` pixels each way, inside the picture. It is worked out from the mask and the picture's size alone, so it comes out the same when the job starts and when
     the answer is put back, and nothing has to be remembered between the two.
  2. **The model is shown the window** at the pixel numbers the file holds, squeezed to 8 bits (`tiffmaster.to_8bit`), with the marked part outlined in red as in any local edit. It sizes it
     to its own working resolution, and the answer comes back at about that size.
  3. **The answer goes back through the mask**, scaled to the window's size, into the window's numbers (`tiffmaster.blend`), and the result is written into a copy of the master
     (`tiffmaster.patch_window`). Every pixel outside the window, and every byte of the file that is not a pixel of the window, is the master's own.

Nothing is converted at any step: no colour profile is applied, none is changed, and the preview PNG that the page shows only carries the master's profile as a tag.
"""

from __future__ import annotations

import os
import shutil
from math import ceil
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from . import localedit, tiffmaster

CONTEXT_FRACTION = 0.5  # the model is shown this much of the marked part's size around it, on each side, so that it can see what the part is in
CONTEXT_MIN = 128  # pixels of the picture, whatever the size of the part
WINDOW_MIN = 768  # the window is at least this many pixels each way (as far as the picture allows), so that a tiny part still has a scene around it
PREVIEW_LONG_SIDE = 2048  # the preview the page shows


@dataclass(frozen=True)
class Window:
    """The part of the master the model works on and the answer goes back into: (left, top, right, bottom) in the master's pixels."""

    box: tuple[int, int, int, int]

    @property
    def width(self) -> int:
        return self.box[2] - self.box[0]

    @property
    def height(self) -> int:
        return self.box[3] - self.box[1]


def marked_box(mask: Image.Image, size: tuple[int, int]) -> tuple[int, int, int, int]:
    """The box of the marked part in the master's own pixels (left, top, right, bottom), rounded outward: the mask's marked pixels' box on the mask's own grid, scaled to the picture.
    Raises `localedit.MaskError` for a mask of another shape or with nothing marked."""
    localedit.check_mask(mask, size)
    grey = localedit.brightness(mask)
    box = grey.point(lambda value: 255 if value >= 128 else 0).getbbox()
    if box is None:  # (a mask larger than the picture whose thin marks vanish when it is scaled: `check_mask` has said so already; this is for the one that passed)
        raise localedit.MaskError("Nothing is marked: paint the part of the picture that should change.")
    width, height = size
    scale_x, scale_y = width / grey.width, height / grey.height
    return (int(box[0] * scale_x), int(box[1] * scale_y), min(width, ceil(box[2] * scale_x)), min(height, ceil(box[3] * scale_y)))  # left and top rounded down, right and bottom up


def window_for(size: tuple[int, int], marked: tuple[int, int, int, int], grow: int, feather: int) -> Window:
    """The window for a marked box: the box widened by the edge's reach and by the context, made at least `WINDOW_MIN` each way, and kept inside the picture (moved, not shrunk, when it
    meets an edge, so a part at the edge still has a full window)."""
    width, height = size
    left, top, right, bottom = marked
    context = max(CONTEXT_MIN, int(CONTEXT_FRACTION * max(right - left, bottom - top)))
    margin = localedit.reach_of(grow, feather) + context
    want_w, want_h = max(WINDOW_MIN, right - left + 2 * margin), max(WINDOW_MIN, bottom - top + 2 * margin)
    want_w, want_h = min(want_w, width), min(want_h, height)
    # centred on the marked part, then slid inside the picture (never shrunk) if it hangs over an edge
    centre_x, centre_y = (left + right) // 2, (top + bottom) // 2
    x0 = min(max(0, centre_x - want_w // 2), width - want_w)
    y0 = min(max(0, centre_y - want_h // 2), height - want_h)
    return Window((x0, y0, x0 + want_w, y0 + want_h))


def region_in_window(mask: Image.Image, size: tuple[int, int], window: Window) -> Image.Image:
    """The marked part as a black and white picture of the window's size (255 = change here), made straight from the mask without ever making it at the master's size: the mask is
    scaled with the part of it under the window as the source, which maps every window pixel exactly where the full-size mask would have put it."""
    grey = localedit.brightness(mask)
    width, height = size
    left, top, right, bottom = window.box
    scale_x, scale_y = grey.width / width, grey.height / height
    scaled = grey.resize((window.width, window.height), Image.Resampling.BILINEAR, box=(left * scale_x, top * scale_y, right * scale_x, bottom * scale_y))
    return scaled.point(lambda value: 255 if value >= 128 else 0)


def window_of(master: Path, info: tiffmaster.MasterInfo, mask_path: Path, grow: int, feather: int) -> tuple[Window, Image.Image]:
    """The window for this master and this mask, and the marked part inside it. The one place the two are worked out, so the job's start and its end agree."""
    with Image.open(mask_path) as mask:
        mask.load()
    size = (info.width, info.height)
    window = window_for(size, marked_box(mask, size), grow, feather)
    return window, region_in_window(mask, size, window)


def prepare_window(master: Path, info: tiffmaster.MasterInfo, mask_path: Path, grow: int, feather: int, out_png: Path) -> Window:
    """Write the picture the model is sent: the window of the master as 8-bit numbers, with the marked part outlined in red outside its line (`localedit.marked_picture`). Returns the window."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    window, region = window_of(master, info, mask_path, grow, feather)
    pixels = tiffmaster.to_8bit(tiffmaster.read_window(master, info, window.box))[..., :3]
    picture = Image.fromarray(np.ascontiguousarray(pixels), "RGB")
    localedit.marked_picture(picture, region).save(out_png, "PNG", compress_level=1)  # the model reads it once: a quick, larger PNG is the right trade
    return window


def compose_master(master: Path, info: tiffmaster.MasterInfo, mask_path: Path, answer_path: Path, grow: int, feather: int, out_tiff: Path, out_preview: Path) -> Window:
    """Put the model's answer back into a copy of the master, through the mask, and make the preview of the result.

    The answer (a PNG at about the model's own size) is scaled to the window and blended into the window's numbers through the edge's alpha (`tiffmaster.blend`: exact where the alpha
    is 0 or 255). The master is copied to `out_tiff` (written beside it and moved into place when it is whole) and only the window's pixel bytes of the copy are changed
    (`tiffmaster.patch_window`). `out_preview` (a PNG, the master's profile as a tag and no conversion) replaces the model's answer file, which is why it is written last."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    window, region = window_of(master, info, mask_path, grow, feather)
    original = tiffmaster.read_window(master, info, window.box)
    alpha = np.asarray(localedit.alpha_of(region, grow, feather))
    with Image.open(answer_path) as answer:
        answer = answer.convert("RGB")
        if answer.size != (window.width, window.height):
            answer = answer.resize((window.width, window.height), Image.Resampling.LANCZOS)  # the model worked at its own size; the window is the master's
        answer_pixels = np.asarray(answer)
    blended = tiffmaster.blend(original, answer_pixels, alpha, info.bits)

    scratch = out_tiff.with_name(out_tiff.name + ".part")
    try:
        shutil.copyfile(master, scratch)  # a real copy (not a link): the copy is about to be written to
        tiffmaster.patch_window(scratch, info, window.box, blended)
        os.replace(scratch, out_tiff)
    finally:
        scratch.unlink(missing_ok=True)
    save_preview(out_tiff, info, out_preview)
    return window


def save_preview(master: Path, info: tiffmaster.MasterInfo, out_png: Path) -> None:
    """The preview PNG of a master: at most `PREVIEW_LONG_SIDE` pixels on its long side, the file's numbers squeezed to 8 bits, and the master's colour profile carried as a tag (not applied)
    so that a browser shows the colours right. Written beside its place and moved in, so a half-written preview is never taken for a whole one."""
    preview = tiffmaster.make_preview(master, info, PREVIEW_LONG_SIDE)
    scratch = out_png.with_name(out_png.name + ".part")
    try:
        preview.save(scratch, "PNG", compress_level=3, **({"icc_profile": info.profile} if info.profile else {}))
        os.replace(scratch, out_png)
    finally:
        scratch.unlink(missing_ok=True)
