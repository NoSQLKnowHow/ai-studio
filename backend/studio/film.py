"""Making a film from still pictures (DESIGN.md §56, Story to screen): each picture is held for a few seconds with a slow move across it, the pictures are joined with a cross-fade, and a piece of
music, if one was chosen, is laid under it, faded in and out. One MP4 that plays anywhere.

The film is made by ffmpeg, the program the Video tab already needs (§46.8), run as a child process. This file does two things and keeps them apart so that each can be tested:
  - `plan` and `build_command` are **pure**: what size, how long, and the exact command line. They are tested on their own, without ffmpeg;
  - `make_film` runs the command, **writes into a `.part` file and moves it into place only when ffmpeg succeeded and the file is there**, so that a film that was interrupted never looks finished.

Choices (DESIGN.md §56.3): the film is H.264 at 25 frames a second and the pictures' own shape (at most 1280 on the long side, both sides even, as H.264 needs); a still picture is moved with
`zoompan` (a slow push in, or a drift, never faster than the eye can ignore); the cross-fade is ffmpeg's `xfade`; the soundtrack is cut to the film's length and faded in over a second and out
over two. A picture is first scaled to twice the film's size so that the move is smooth and not stepped (zoompan moves in whole pixels).
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

FPS = 25
LONG_SIDE = 1280
SECONDS_MIN, SECONDS_MAX, SECONDS_DEFAULT = 2.0, 10.0, 4.0
FADE_MIN, FADE_MAX, FADE_DEFAULT = 0.3, 1.5, 0.8
MOTIONS = ("push", "drift", "still")
MOTION_DEFAULT = "push"
SCENES_MIN, SCENES_MAX, SCENES_DEFAULT = 2, 8, 5
TIMEOUT_SECONDS = 900
AUDIO_FADE_IN, AUDIO_FADE_OUT = 1.0, 2.0


class FilmError(Exception):
    """A film that could not be made, in words (and what to try)."""

    def __init__(self, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.message, self.hint = message, hint


@dataclass(frozen=True)
class FilmPlan:
    width: int
    height: int
    seconds: float  # how long each picture is shown, counting the cross-fade into the next
    fade: float
    motion: str
    scenes: int

    @property
    def total(self) -> float:
        """The film's length: every picture for `seconds`, less the overlap of each cross-fade."""
        return self.scenes * self.seconds - (self.scenes - 1) * self.fade


def film_size(picture_width: int, picture_height: int) -> tuple[int, int]:
    """The film's size for pictures of this shape: the long side `LONG_SIDE` (or the picture's own, if it is smaller), the short side in proportion, both even (H.264 needs it)."""
    scale = min(1.0, LONG_SIDE / max(picture_width, picture_height))
    even = lambda value: max(2, int(value * scale / 2 + 0.5) * 2)  # noqa: E731  (half rounds up, whatever Python's `round` does with halves)
    return even(picture_width), even(picture_height)


def plan(picture_size: tuple[int, int], scenes: int, seconds: float, fade: float, motion: str) -> FilmPlan:
    """The film that is asked for, checked: how many pictures, how long each, how long the cross-fade and which move. Raises FilmError."""
    if not SCENES_MIN <= scenes <= SCENES_MAX:
        raise FilmError(f"A film has {SCENES_MIN} to {SCENES_MAX} pictures; this one has {scenes}.")
    if not SECONDS_MIN <= seconds <= SECONDS_MAX:
        raise FilmError(f"Each picture is shown for {SECONDS_MIN:g} to {SECONDS_MAX:g} seconds; this one says {seconds:g}.")
    if not FADE_MIN <= fade <= FADE_MAX:
        raise FilmError(f"The cross-fade is {FADE_MIN:g} to {FADE_MAX:g} seconds; this one says {fade:g}.")
    if fade * 2 >= seconds:
        raise FilmError(f"The cross-fade ({fade:g} s) must be less than half the time a picture is shown ({seconds:g} s).")
    if motion not in MOTIONS:
        raise FilmError(f"The move is one of: {', '.join(MOTIONS)}.")
    width, height = film_size(*picture_size)
    return FilmPlan(width, height, seconds, fade, motion, scenes)


def _zoompan(plan_: FilmPlan, frames: int, index: int) -> str:
    """The filter that moves slowly across one picture for `frames` frames. The picture has already been scaled to twice the film's size. The picture comes in as a LOOPED VIDEO (one frame for
    every frame of its time), so zoompan is told `d=1`: it makes one frame for each frame that comes in, and `on` counts them. (With `d=frames`, as for a single still image, it would make
    `frames` frames for each of the `frames` that come in: 100 times too many, which is slow and wrong.)"""
    size = f"{plan_.width}x{plan_.height}"
    if plan_.motion == "still":
        return f"zoompan=z=1:d=1:s={size}:fps={FPS}"
    step = 0.15 / frames  # a push of 15 % over the whole time the picture is shown
    if plan_.motion == "push":
        z = f"min(1+{step:.7f}*on,1.15)"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    else:  # drift: a little in, and across: left to right on one picture, right to left on the next, so that a run of pictures does not all slide the same way
        z = "1.12"
        travel = "(iw-iw/zoom)*on/" + str(frames)
        x = travel if index % 2 == 0 else f"(iw-iw/zoom)-{travel}"
        y = "ih/2-(ih/zoom/2)"
    return f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={size}:fps={FPS}"


def build_command(ffmpeg: str, pictures: Sequence[Path], out: Path, plan_: FilmPlan, soundtrack: Optional[Path] = None) -> list[str]:
    """The ffmpeg command line for the film: each picture looped for its time, scaled, moved, then joined by cross-fades; the soundtrack, if any, cut and faded. Written to `out` (the caller
    gives a `.part` name and moves it)."""
    if len(pictures) != plan_.scenes:
        raise FilmError(f"The film is planned for {plan_.scenes} pictures and has {len(pictures)}.")
    frames = int(round(plan_.seconds * FPS))
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    for picture in pictures:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{plan_.seconds:.3f}", "-i", str(picture)]
    if soundtrack is not None:
        cmd += ["-i", str(soundtrack)]
    parts = []
    for index in range(plan_.scenes):
        # scaled to cover twice the film's size and cut to its shape (the pictures are the shape of the film, so nothing is lost but a hair), then moved
        parts.append(f"[{index}:v]scale={plan_.width * 2}:{plan_.height * 2}:force_original_aspect_ratio=increase,crop={plan_.width * 2}:{plan_.height * 2},setsar=1,"
                     f"{_zoompan(plan_, frames, index)},format=yuv420p[v{index}]")
    last = "v0"
    for index in range(1, plan_.scenes):
        offset = index * (plan_.seconds - plan_.fade)
        parts.append(f"[{last}][v{index}]xfade=transition=fade:duration={plan_.fade:.3f}:offset={offset:.3f}[x{index}]")
        last = f"x{index}"
    maps = ["-map", f"[{last}]"]
    if soundtrack is not None:
        total = plan_.total
        parts.append(f"[{plan_.scenes}:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,afade=t=in:st=0:d={AUDIO_FADE_IN:g},afade=t=out:st={max(0.0, total - AUDIO_FADE_OUT):.3f}:d={AUDIO_FADE_OUT:g}[a]")
        maps += ["-map", "[a]"]
    cmd += ["-filter_complex", ";".join(parts), *maps, "-t", f"{plan_.total:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"]
    if soundtrack is not None:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", "-f", "mp4", str(out)]
    return cmd


def make_film(ffmpeg: str, pictures: Sequence[Path], out: Path, plan_: FilmPlan, soundtrack: Optional[Path] = None, *, timeout: int = TIMEOUT_SECONDS) -> int:
    """Make the film at `out` and return its size in bytes. It is written to `<out>.part` and moved into place only when ffmpeg says it succeeded and the file is there, so that a film that was
    interrupted never looks finished. Raises FilmError, in words (ffmpeg's own words are kept, cut to what fits, since they say what is wrong)."""
    for picture in [*pictures, *([soundtrack] if soundtrack else [])]:
        if not Path(picture).is_file():
            raise FilmError(f"A file the film needs is not there: {Path(picture).name}.", "The pictures and the music are in the studio's data folder; was one deleted?")
    for picture in pictures:  # a picture ffmpeg cannot read does not make it stop: with `-loop 1` it asks for the same broken frame again until the timeout (seen in the tests), so each is opened here first
        try:
            from PIL import Image

            with Image.open(picture) as opened:
                opened.load()
        except Exception as exc:  # noqa: BLE001  (PIL raises several kinds for a damaged file)
            raise FilmError(f"A picture the film needs cannot be read: {Path(picture).name} ({type(exc).__name__}).", "The file may be damaged. Make that scene again.") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(out.name + ".part")
    cmd = build_command(ffmpeg, pictures, partial, plan_, soundtrack)
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)  # noqa: S603 (a list, no shell; the paths are the studio's own)
    except FileNotFoundError as exc:
        raise FilmError(f"ffmpeg could not be run ({ffmpeg}).", "The studio's image has ffmpeg; STUDIO_VIDEO_FFMPEG names another program if you changed it.") from exc
    except subprocess.TimeoutExpired as exc:
        partial.unlink(missing_ok=True)
        raise FilmError(f"ffmpeg did not finish in {timeout // 60} minutes.", "Fewer pictures, or a shorter film.") from exc
    except OSError as exc:
        raise FilmError(f"ffmpeg could not be run ({exc.strerror or exc}).") from exc
    try:
        if done.returncode != 0 or not partial.is_file() or partial.stat().st_size == 0:
            said = " ".join(done.stderr.decode("utf-8", "replace").split())[-400:]
            raise FilmError(f"ffmpeg could not make the film (exit code {done.returncode}). {said}".strip(), "The message is ffmpeg's own; a picture or the music may be unreadable.")
        os.replace(partial, out)
    finally:
        partial.unlink(missing_ok=True)
    return out.stat().st_size
