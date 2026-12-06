"""TIFF files written by hand, for the tests of big-TIFF local edits (DESIGN.md §49).

Pillow cannot write a 16-bit colour TIFF, a file in strips of a chosen height, or a tiled one, and those are the files a raw converter exports and the ones whose pixels the studio has to find
in place. So this writes them: an uncompressed, chunky RGB(A) TIFF of 8 or 16 bits in either byte order, in strips or tiles, with a colour profile and an XMP block, and, when asked, the
tags that make the studio refuse the file (compression, planes, orientation, a predictor, other sample formats).

**The layout depends only on the shape and the options, never on the pixels**, so two files written with the same options and arrays of the same shape differ only in their pixel bytes. That
is what lets a test say "the patched file must be byte for byte the file written with the new pixels": an oracle that does not use the code under test.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Optional

import numpy as np

# TIFF field types: (code, bytes per value, struct letter)
BYTE, ASCII, SHORT, LONG, RATIONAL, UNDEFINED = (1, 1, "B"), (2, 1, "s"), (3, 2, "H"), (4, 4, "I"), (5, 8, "II"), (7, 1, "B")


def write_tiff(path: Path, array: np.ndarray, *, order: str = "<", rows_per_strip: Optional[int] = None, tile: Optional[tuple[int, int]] = None, icc: Optional[bytes] = None,
               xmp: Optional[bytes] = b"<x:xmpmeta>the photographer's notes</x:xmpmeta>", compression: int = 1, photometric: int = 2, planar: int = 1, orientation: int = 1,
               predictor: Optional[int] = None, sample_format: Optional[int] = None, bits_override: Optional[tuple[int, ...]] = None, software: bytes = b"Phocus test\x00") -> None:
    """Write `array` (rows, columns, samples; uint8 or uint16) to `path` as a TIFF. `tile` is (height, width) of a tile, else the file is in strips of `rows_per_strip` rows (the whole
    picture in one strip by default). The other options only set tags, to make files the studio must refuse."""
    height, width, samples = array.shape
    sample_bytes = array.dtype.itemsize
    dtype = np.dtype(f"{order}u2" if sample_bytes == 2 else "u1")
    chunks: list[bytes] = []
    if tile:
        th, tw = tile
        padded = np.zeros((-(-height // th) * th, -(-width // tw) * tw, samples), dtype=array.dtype)  # a tile is always whole: the picture's edge tiles are padded
        padded[:height, :width] = array
        for ty in range(0, padded.shape[0], th):
            for tx in range(0, padded.shape[1], tw):
                chunks.append(padded[ty:ty + th, tx:tx + tw].astype(dtype).tobytes())
    else:
        rps = rows_per_strip or height
        for top in range(0, height, rps):
            chunks.append(array[top:top + rps].astype(dtype).tobytes())

    out = bytearray(b"II*\x00" if order == "<" else b"MM\x00*") + b"\0\0\0\0"  # the IFD's place is filled in at the end
    offsets = []
    for chunk in chunks:
        offsets.append(len(out))
        out += chunk
        if len(out) % 2:
            out += b"\0"

    def pack(kind, values) -> bytes:
        """The bytes of a tag's values in the file's byte order (rationals are given as numerator, denominator, numerator, ...)."""
        if kind in (BYTE, ASCII, UNDEFINED):
            return bytes(values)
        letter = {SHORT: "H", LONG: "I", RATIONAL: "I"}[kind]
        return struct.pack(order + letter * len(values), *values)

    entries: list[tuple[int, tuple, int, bytes]] = []  # (tag, kind, count, value bytes)

    def add(tag: int, kind, values) -> None:
        count = len(values) if kind is not RATIONAL else len(values) // 2
        entries.append((tag, kind, count, pack(kind, values)))

    bits = bits_override or (sample_bytes * 8,) * samples
    add(256, LONG, [width])
    add(257, LONG, [height])
    add(258, SHORT, list(bits))
    add(259, SHORT, [compression])
    add(262, SHORT, [photometric])
    add(274, SHORT, [orientation])
    add(277, SHORT, [samples])
    add(284, SHORT, [planar])
    add(282, RATIONAL, [300, 1])
    add(283, RATIONAL, [300, 1])
    add(305, ASCII, software)
    if samples == 4:
        add(338, SHORT, [2])  # the fourth sample is an alpha (unassociated)
    if predictor is not None:
        add(317, SHORT, [predictor])
    if sample_format is not None:
        add(339, SHORT, [sample_format] * samples)
    if xmp is not None:
        add(700, BYTE, xmp)
    if icc is not None:
        add(34675, UNDEFINED, icc)
    counts = [len(chunk) for chunk in chunks]
    if tile:
        add(322, LONG, [tile[1]])
        add(323, LONG, [tile[0]])
        add(324, LONG, offsets)
        add(325, LONG, counts)
    else:
        add(278, LONG, [rows_per_strip or height])
        add(273, LONG, offsets)
        add(279, LONG, counts)
    entries.sort(key=lambda e: e[0])

    # values of four bytes or fewer live in the entry itself; the rest go after the pixels, and the entry holds their place
    table = bytearray()
    blobs = bytearray()
    blob_base = len(out)
    for tag, kind, count, value in entries:
        if len(value) <= 4:
            field = value.ljust(4, b"\0")
        else:
            field = struct.pack(order + "I", blob_base + len(blobs))
            blobs += value + (b"\0" if len(value) % 2 else b"")
        table += struct.pack(order + "HHI", tag, kind[0], count) + field
    out += blobs
    ifd_at = len(out)
    out += struct.pack(order + "H", len(entries)) + bytes(table) + struct.pack(order + "I", 0)
    out[4:8] = struct.pack(order + "I", ifd_at)
    Path(path).write_bytes(bytes(out))


def random_picture(height: int, width: int, samples: int = 3, bits: int = 16, seed: int = 0) -> np.ndarray:
    """A picture in which no two pixels are alike, so a wrong pixel is found."""
    rng = np.random.default_rng(seed)
    high = 1 << bits
    return rng.integers(0, high, (height, width, samples), dtype=np.uint16 if bits == 16 else np.uint8)
