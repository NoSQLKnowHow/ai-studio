"""A big TIFF kept exactly as it was made, and read and changed in place (DESIGN.md §49).

A photograph developed in a raw converter (Hasselblad's Phocus, for one) and exported as a TIFF is a 16-bit, hundred-megapixel, colour-profiled file, and what its owner wants from this
studio is to change ONE PART of it and have the rest stay exactly as it was: every pixel, the profile, the EXIF and every other tag. So this module does not decode the file into a
picture and encode another: it **reads the pixel bytes where they lie in the file**, and **writes the changed pixel bytes where they lie**, in a copy, and touches nothing else.

What that needs from the file (anything else is refused, in words, by `inspect_master`):
  * **not compressed** (TIFF compression 1): the bytes of a row are then where the strip or tile table says, and a changed pixel is a changed byte at a known place. A compressed file
    would have to be re-encoded, which is a different file;
  * **chunky RGB** (red, green, blue of a pixel side by side), 8 or 16 bits for every sample, an optional fourth sample (an alpha, left alone), in strips or in tiles, in either byte order;
  * **upright** (Orientation 1): the page's picture and the marked part are in the order the pixels lie. (A file with another orientation would show sideways to the model.)

Nothing here converts a colour: the numbers in the file are the numbers read and the numbers written, and the profile is only ever copied as a tag (into the preview PNG, so that a browser
shows it right). The 8-bit window the model is given is those numbers squeezed to 8 bits (`to_8bit`), and what comes back is expanded to 16 (`from_8bit`): the two are exact inverses
of each other on 8-bit values, so an untouched 8-bit value goes back to the 16-bit value it would have been.

Pure numpy and Pillow, no other dependency: Pillow reads the tags (it is the TIFF reader the studio already has) and numpy reads and writes the pixel bytes through a memory map, so a 600 MB
file is never held in memory and a window of it costs only the window.
"""

from __future__ import annotations

import io
import threading
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from typing import Iterator, Optional

from PIL import Image

# the TIFF tags that matter here (TIFF 6.0, and the ICC profile tag of the ICC specification)
T_WIDTH, T_LENGTH, T_BITS, T_COMPRESSION, T_PHOTOMETRIC = 256, 257, 258, 259, 262
T_STRIP_OFFSETS, T_SAMPLES, T_ROWS_PER_STRIP, T_STRIP_COUNTS, T_PLANAR = 273, 277, 278, 279, 284
T_ORIENTATION, T_PREDICTOR = 274, 317
T_TILE_WIDTH, T_TILE_LENGTH, T_TILE_OFFSETS, T_TILE_COUNTS = 322, 323, 324, 325
T_EXTRA_SAMPLES, T_SAMPLE_FORMAT, T_ICC = 338, 339, 34675

MAGICS = (b"II*\x00", b"MM\x00*")  # classic TIFF, little and big endian
BIGTIFF_MAGICS = (b"II+\x00", b"MM\x00+")  # BigTIFF (files over 4 GB): Pillow cannot read them, and none of the files this is for is one
COMPRESSION_NAMES = {5: "LZW", 8: "Deflate (ZIP)", 32946: "Deflate (ZIP)", 7: "JPEG", 34712: "JPEG 2000", 32773: "PackBits", 34925: "LZMA", 50000: "Zstandard"}

_bomb_lock = threading.Lock()


class MasterRefused(ValueError):
    """The TIFF cannot be kept and changed in place; the message says why and what to do, in words the page can show."""


@dataclass(frozen=True)
class MasterInfo:
    """What `inspect_master` learned from the file's first image: enough to find any pixel's bytes, and to say what the file is."""

    width: int
    height: int
    bits: int  # per sample: 8 or 16
    samples: int  # per pixel: 3 (red, green, blue) or 4 (an alpha as well)
    byte_order: str  # "<" or ">", the file's own
    tiled: bool
    chunk_height: int  # rows in a strip, or in a tile
    chunk_width: int  # the whole width for strips, or a tile's
    offsets: tuple[int, ...]  # where each strip or tile's bytes begin in the file
    counts: tuple[int, ...]  # and how many there are of them
    profile: Optional[bytes]  # the ICC profile as the file holds it (never converted with: copied)
    profile_name: Optional[str]  # its description, for words ("Adobe RGB (1998)"), when it can be read
    file_bytes: int

    @property
    def dtype(self) -> np.dtype:
        """The numpy type of one sample as the file stores it (its own byte order)."""
        import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
        return np.dtype(f"{self.byte_order}u2" if self.bits == 16 else "u1")

    @property
    def megapixels(self) -> float:
        return self.width * self.height / 1e6


@contextmanager
def _bomb_guard_lifted() -> Iterator[None]:
    """Pillow refuses (and, from half that, warns about) a picture of more than about 179 (89) megapixels when it is opened. Opening only reads the tags here, never the pixels, so the guard
    is lifted for the moment and put back; the studio's own limit (`STUDIO_MAX_MASTER_MP`) is what says how big is too big."""
    with _bomb_lock, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        saved = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = None
        try:
            yield
        finally:
            Image.MAX_IMAGE_PIXELS = saved


def _tuple(value: object) -> tuple:
    """A tag's value as a tuple (Pillow gives a single number for a tag with one value)."""
    if value is None:
        return ()
    return tuple(value) if isinstance(value, (tuple, list)) else (value,)


def _read_tags(path: Path):
    """The tags of the file's first image, as Pillow's own TIFF reader parses them, **without** asking Pillow to set up the pixels: that setup refuses combinations (a compressed 16-bit
    RGB file, say) before this module can say, in its own words, what is wrong with them. Falls back to opening the image if the reader's internals are not as expected (a different Pillow)."""
    try:
        from PIL import TiffImagePlugin

        with open(path, "rb") as handle:
            tags = TiffImagePlugin.ImageFileDirectory_v2(handle.read(8))
            handle.seek(tags.next)
            tags.load(handle)
        return tags
    except (AttributeError, TypeError):
        with _bomb_guard_lifted(), Image.open(path) as image:
            return image.tag_v2


def looks_like_tiff(head: bytes) -> bool:
    """Whether the first bytes of a file say it is a TIFF (of either kind): how the upload tells a big master from an ordinary picture."""
    return head[:4] in MAGICS or head[:4] in BIGTIFF_MAGICS


def inspect_master(path: Path) -> MasterInfo:
    """Read the tags of the file's first image and decide whether it can be kept and changed in place. Raises `MasterRefused` in words when it cannot."""
    with open(path, "rb") as handle:
        head = handle.read(4)
    if head in BIGTIFF_MAGICS:
        raise MasterRefused("This is a BigTIFF (a file over 4 GB), which the studio cannot read. A hundred-megapixel photograph is well under that: export it as an ordinary TIFF.")
    if head not in MAGICS:
        raise MasterRefused("That is not a TIFF file.")
    try:
        tags = _read_tags(path)
        fields = {tag: tags.get(tag) for tag in (T_WIDTH, T_LENGTH, T_BITS, T_COMPRESSION, T_PHOTOMETRIC, T_SAMPLES, T_PLANAR, T_ORIENTATION, T_PREDICTOR, T_SAMPLE_FORMAT,
                                                  T_ROWS_PER_STRIP, T_TILE_WIDTH, T_TILE_LENGTH, T_EXTRA_SAMPLES)}
        strip_offsets, strip_counts = _tuple(tags.get(T_STRIP_OFFSETS)), _tuple(tags.get(T_STRIP_COUNTS))
        tile_offsets, tile_counts = _tuple(tags.get(T_TILE_OFFSETS)), _tuple(tags.get(T_TILE_COUNTS))
        profile = tags.get(T_ICC)
        byte_order = "<" if head[:2] == b"II" else ">"  # the file's own, from its first two bytes (Pillow does not offer it publicly)
    except Exception as exc:  # a header Pillow cannot make sense of
        raise MasterRefused(f"The TIFF could not be read ({type(exc).__name__}). Its header is damaged or it is not an ordinary TIFF.") from None

    width, height = int(fields[T_WIDTH] or 0), int(fields[T_LENGTH] or 0)
    bits = _tuple(fields[T_BITS])
    samples = int(fields[T_SAMPLES] or 1)
    compression = int(fields[T_COMPRESSION] or 1)
    if width <= 0 or height <= 0:
        raise MasterRefused("The TIFF has no size.")
    if compression != 1:
        name = COMPRESSION_NAMES.get(compression, f"type {compression}")
        raise MasterRefused(f"This TIFF is compressed ({name}). The studio keeps every byte of your file by changing it in place, which needs an uncompressed TIFF: export it from your "
                            "raw converter (Phocus) with no compression.")
    if int(fields[T_PHOTOMETRIC] if fields[T_PHOTOMETRIC] is not None else -1) != 2 or samples not in (3, 4):
        raise MasterRefused("Only RGB TIFFs (red, green and blue, with at most an alpha) can be edited. This one is greyscale, CMYK, Lab or has a palette.")
    if int(fields[T_PLANAR] or 1) != 1:
        raise MasterRefused("This TIFF keeps its red, green and blue in separate planes; the studio needs them side by side (an ordinary export does).")
    if len(set(bits)) != 1 or bits[0] not in (8, 16) or len(bits) != samples:
        raise MasterRefused(f"This TIFF has {'/'.join(str(b) for b in bits)} bits per sample; the studio edits 8-bit and 16-bit files.")
    if _tuple(fields[T_SAMPLE_FORMAT]) not in ((), (1,) * samples):
        raise MasterRefused("This TIFF holds floating point or signed numbers; the studio edits whole-number files (8 or 16 bits).")
    if int(fields[T_PREDICTOR] or 1) != 1:
        raise MasterRefused("This TIFF uses a predictor, which an uncompressed file does not need and cannot be changed in place.")
    if int(fields[T_ORIENTATION] or 1) != 1:
        raise MasterRefused("This TIFF is stored rotated (its Orientation tag is not 1), so it would look sideways to the model and the marked part would not line up. Export it upright.")

    tiled = bool(fields[T_TILE_WIDTH])
    if tiled:
        chunk_w, chunk_h, offsets, counts = int(fields[T_TILE_WIDTH]), int(fields[T_TILE_LENGTH] or 0), tile_offsets, tile_counts
    else:
        chunk_w, chunk_h, offsets, counts = width, int(fields[T_ROWS_PER_STRIP] or height), strip_offsets, strip_counts
        chunk_h = min(chunk_h, height) or height  # a "rows per strip" of 2^32-1 means the whole picture in one strip
    if chunk_w <= 0 or chunk_h <= 0:
        raise MasterRefused("The TIFF's layout is damaged (a strip or a tile with no size).")

    # the chunks the layout implies, and the bytes each must have: anything else is a file this reader would misread, so it is refused and not guessed at
    across = ceil(width / chunk_w) if tiled else 1
    down = ceil(height / chunk_h)
    if len(offsets) != across * down or len(counts) != len(offsets):
        raise MasterRefused("The TIFF's layout is damaged (its table of where the pixels are does not match its size).")
    sample_bytes = bits[0] // 8
    for index, count in enumerate(counts):
        if tiled:
            expected = chunk_h * chunk_w * samples * sample_bytes  # a tile is always whole, the padding in the edge ones included
        else:
            expected = (min(chunk_h, height - index * chunk_h)) * width * samples * sample_bytes
        if int(count) != expected:
            raise MasterRefused("This TIFF's pixels are not stored plainly (a strip or tile is not the size an uncompressed one must be).")
    file_bytes = Path(path).stat().st_size
    if any(int(offset) + int(count) > file_bytes for offset, count in zip(offsets, counts)):
        raise MasterRefused("The TIFF is cut short: its pixels run past the end of the file. It was not copied completely.")

    return MasterInfo(
        width=width, height=height, bits=int(bits[0]), samples=samples, byte_order=byte_order, tiled=tiled, chunk_height=chunk_h, chunk_width=chunk_w,
        offsets=tuple(int(o) for o in offsets), counts=tuple(int(c) for c in counts), profile=bytes(profile) if profile else None,
        profile_name=_profile_name(bytes(profile)) if profile else None, file_bytes=file_bytes,
    )


def _profile_name(profile: bytes) -> Optional[str]:
    """The profile's description (for words only), or None when this build of Pillow has no colour tool or the profile cannot be read."""
    try:
        from PIL import ImageCms

        return (ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(profile))) or "").strip() or None
    except Exception:
        return None


# ---------------------------------------------------------------- finding pixels in the file
def _chunk_rect(info: MasterInfo, index: int) -> tuple[int, int, int, int]:
    """Where in the picture chunk `index` is (top, left, visible rows, visible columns): a strip is whole rows, a tile a block (the edge ones are cut at the picture's edge)."""
    if info.tiled:
        across = ceil(info.width / info.chunk_width)
        top, left = (index // across) * info.chunk_height, (index % across) * info.chunk_width
    else:
        top, left = index * info.chunk_height, 0
    return top, left, min(info.chunk_height, info.height - top), min(info.chunk_width, info.width - left)


def _chunk_view(mapped: np.ndarray, info: MasterInfo, index: int) -> np.ndarray:
    """The bytes of chunk `index` as an array of (rows, columns, samples) of the file's own number type: for a strip the rows it holds, for a tile the whole tile (padding included).
    A view into the map, so writing to it writes the file."""
    rows = info.chunk_height if info.tiled else _chunk_rect(info, index)[2]
    cols = info.chunk_width
    start = info.offsets[index]
    raw = mapped[start:start + rows * cols * info.samples * (info.bits // 8)]
    return raw.view(info.dtype).reshape(rows, cols, info.samples)


def _chunks_in(info: MasterInfo, box: tuple[int, int, int, int]) -> Iterator[tuple[int, slice, slice, slice, slice]]:
    """The chunks that hold any of `box` (left, top, right, bottom), each with the rows and columns of it inside the chunk and inside the box:
    (index, chunk rows, chunk columns, box rows, box columns). The one place that knows how strips and tiles tile the picture."""
    left, top, right, bottom = box
    for index in range(len(info.offsets)):
        c_top, c_left, rows, cols = _chunk_rect(info, index)
        y0, y1, x0, x1 = max(top, c_top), min(bottom, c_top + rows), max(left, c_left), min(right, c_left + cols)
        if y0 < y1 and x0 < x1:
            yield index, slice(y0 - c_top, y1 - c_top), slice(x0 - c_left, x1 - c_left), slice(y0 - top, y1 - top), slice(x0 - left, x1 - left)


def check_box(info: MasterInfo, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    left, top, right, bottom = box
    if not (0 <= left < right <= info.width and 0 <= top < bottom <= info.height):
        raise ValueError(f"The window {box} is not inside the {info.width}x{info.height} picture.")
    return box


def read_window(path: Path, info: MasterInfo, box: tuple[int, int, int, int]) -> np.ndarray:
    """The pixels of `box` (left, top, right, bottom) as an array of (rows, columns, samples) in the file's numbers (16-bit stays 16-bit), read straight from the file: only the window's
    pages are touched. Native byte order, so the arithmetic on it is the plain kind."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    left, top, right, bottom = check_box(info, box)
    out = np.empty((bottom - top, right - left, info.samples), dtype=info.dtype.newbyteorder("="))
    mapped = np.memmap(path, dtype=np.uint8, mode="r")
    try:
        for index, rows, cols, out_rows, out_cols in _chunks_in(info, box):
            out[out_rows, out_cols] = _chunk_view(mapped, info, index)[rows, cols]
    finally:
        del mapped
    return out


def patch_window(path: Path, info: MasterInfo, box: tuple[int, int, int, int], pixels: np.ndarray) -> None:
    """Write `pixels` (rows, columns, 3 or 4) into `box` of the file at `path`, **changing only the bytes of the first three samples of those pixels**: a fourth sample (an alpha), the
    pixels around the window, every tag, the profile and the EXIF are not touched. `path` must be a COPY of the master (the master itself is never opened for writing)."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    left, top, right, bottom = check_box(info, box)
    if pixels.shape[:2] != (bottom - top, right - left) or pixels.shape[2] < 3:
        raise ValueError("The new pixels are not the size of the window.")
    mapped = np.memmap(path, dtype=np.uint8, mode="r+")
    try:
        for index, rows, cols, in_rows, in_cols in _chunks_in(info, box):
            _chunk_view(mapped, info, index)[rows, cols, :3] = pixels[in_rows, in_cols, :3]  # numpy converts to the file's byte order on the way in
        mapped.flush()
    finally:
        del mapped


# ---------------------------------------------------------------- 8 bits and 16 bits
def to_8bit(pixels: np.ndarray) -> np.ndarray:
    """A window's numbers as 8-bit ones, for the model: 16-bit values divided by 257 and rounded (so 65535 is 255 and 257 is 1), 8-bit ones as they are. No colour conversion."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    if pixels.dtype.itemsize == 1:
        return pixels
    return ((pixels.astype(np.uint32) + 128) // 257).astype(np.uint8)


def from_8bit(pixels: np.ndarray, bits: int) -> np.ndarray:
    """8-bit numbers as the file's: 16-bit ones are the value times 257 (255 is 65535), the exact inverse of `to_8bit` on values that went through it."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    return pixels.astype(np.uint16) * 257 if bits == 16 else pixels


def blend(original: np.ndarray, answer8: np.ndarray, alpha: np.ndarray, bits: int) -> np.ndarray:
    """The window with the model's answer put in through `alpha` (0 to 255, a rows-by-columns array): `(original * (255 - alpha) + answer * alpha) / 255`, rounded. **Exact at the
    ends**: where alpha is 0 the result is the original number and where it is 255 the answer's, so everything the mask says to keep is bit-for-bit what was in the file. Only the first
    three samples are blended; a fourth is passed through. Integer arithmetic, so there is no rounding of the originals' 16 bits."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    answer = from_8bit(answer8, bits).astype(np.uint32)
    keep = original[..., :3].astype(np.uint32)
    weight = alpha.astype(np.uint32)[..., None]
    mixed = ((keep * (255 - weight) + answer * weight + 127) // 255).astype(original.dtype)
    out = original.copy()
    out[..., :3] = mixed
    return out


# ---------------------------------------------------------------- the preview
def make_preview(path: Path, info: MasterInfo, long_side: int = 2048) -> Image.Image:
    """An 8-bit RGB picture of the whole TIFF for the page and the model, at most `long_side` pixels on its long side, made by averaging whole blocks of pixels (a box filter) in bands of
    rows so that the picture is never in memory at full size. Its colours are the file's numbers squeezed to 8 bits; **the profile is not applied**: the caller puts it in the PNG as a
    tag (`info.profile`), which a browser reads to show the colours right without any value changing."""
    import numpy as np  # imported when a TIFF is worked on, not when the server starts (the API process stays light, DESIGN.md §49.2)
    factor = max(1, ceil(max(info.width, info.height) / long_side))
    out_w, out_h = ceil(info.width / factor), ceil(info.height / factor)
    preview = Image.new("RGB", (out_w, out_h))
    band = factor * 96  # rows a time: a multiple of the factor, so the bands join exactly (about 40 MB of a 16-bit hundred megapixel file's rows at a time)
    for top in range(0, info.height, band):
        bottom = min(info.height, top + band)
        rows8 = to_8bit(read_window(path, info, (0, top, info.width, bottom)))[..., :3]
        piece = Image.fromarray(np.ascontiguousarray(rows8), "RGB")
        preview.paste(piece.reduce(factor) if factor > 1 else piece, (0, top // factor))
    return preview
