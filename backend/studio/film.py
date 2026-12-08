"""Making a film from still pictures (DESIGN.md §56, Story to screen): each picture is held for a few seconds with a slow move across it, the pictures are joined with a cross-fade, and a piece of
music, if one was chosen, is laid under it, faded in and out. One MP4 that plays anywhere.

The film is made by ffmpeg, the program the Video tab already needs (§46.8), run as a child process. This file does two things and keeps them apart so that each can be tested:
  - `plan` and `build_command` are **pure**: what size, how long, and the exact command line. They are tested on their own, without ffmpeg;
  - `make_film` runs the command, **writes into a `.part` file and moves it into place only when ffmpeg succeeded and the file is there**, so that a film that was interrupted never looks finished.

Choices (DESIGN.md §56.3): the film is H.264 at 25 frames a second and the pictures' own shape (at most 1280 on the long side, both sides even, as H.264 needs); a still picture is moved with
`perspective` (a slow push in, or a drift, never faster than the eye can ignore); the cross-fade is ffmpeg's `xfade`; the soundtrack is cut to the film's length and faded in over a second and out
over two.

**Why `perspective` and not `zoompan` (DESIGN.md §56.6):** `zoompan` cuts out a rectangle of WHOLE pixels of its input for every frame, so the picture moves in whole-pixel steps of the input. Scaled to
twice the film's size first, as 1.32 did, that is steps of half a pixel of the film that come and go unevenly: a marker in the picture strayed 0.3 px (at most 0.7 px) from a smooth path and its speed
changed by up to 1.5 px between two frames, which is a plain shake on a slow push, and it still showed at 8 times the size (0.4 px). `perspective` with `eval=frame` takes its four corners as
expressions of the frame number in FRACTIONS of a pixel and samples with a cubic filter, so the same marker strays 0.015 px (at most 0.06 px) and its speed changes by 0.12 px, the encoder's own noise.
The picture is scaled once to `CANVAS` times the film's size (so that, at the end of a push, there is still at least as much picture as film) and scaled down to the film's size after the move.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

FPS = 25
LONG_SIDE = 1280
CANVAS = 1.5  # the picture is made this many times the film's size before it is moved and made the film's size after: at the end of a push (15 %) each pixel of the film is still made of more than one of the canvas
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


PUSH = 0.15  # a push in is 15 % over the whole time a picture is shown
DRIFT_ZOOM = 1.12  # a drift is made at this zoom, and slides across what that leaves out of the picture


def _canvas(plan_: FilmPlan) -> tuple[int, int]:
    """The size a picture is made before it is moved: `CANVAS` times the film's, both sides even."""
    even = lambda value: max(2, int(value * CANVAS / 2 + 0.5) * 2)  # noqa: E731
    return even(plan_.width), even(plan_.height)


def _move(plan_: FilmPlan, frames: int, index: int) -> str:
    """The filter that moves slowly across one picture, which has been made the canvas's size, for `frames` frames; "" for a picture that does not move.

    It is `perspective` with `sense=source`: the four corners are the four corners, in the picture, of the part of it that is the whole frame now, and they are EXPRESSIONS evaluated for every frame
    (`eval=frame`) in whole and fractional pixels of the picture (`W` and `H` are its size, `on` the number of the frame being made, counted from 0): that is what makes the move smooth, where a
    crop in whole pixels is not (see the module's words). The picture comes in as a LOOPED VIDEO, one frame for every frame of its time, so `on` runs from 0 to `frames - 1` and the move ends
    where the cross-fade does. Corners: left top, right top, left bottom, right bottom."""
    if plan_.motion == "still":
        return ""
    if plan_.motion == "push":
        zoom = f"min(1+{PUSH / frames:.7f}*on,{1 + PUSH})"
        left, right = f"W/2-W/(2*{zoom})", f"W/2+W/(2*{zoom})"
        top, bottom = f"H/2-H/(2*{zoom})", f"H/2+H/(2*{zoom})"
    else:  # drift: a little in, and across: left to right on one picture, right to left on the next, so that a run of pictures does not all slide the same way
        progress = f"(on/{frames})" if index % 2 == 0 else f"(1-on/{frames})"
        left = f"(W-W/{DRIFT_ZOOM})*{progress}"
        right = f"{left}+W/{DRIFT_ZOOM}"
        top, bottom = f"H/2-H/(2*{DRIFT_ZOOM})", f"H/2+H/(2*{DRIFT_ZOOM})"
    return (f"perspective=x0='{left}':y0='{top}':x1='{right}':y1='{top}':x2='{left}':y2='{bottom}':x3='{right}':y3='{bottom}':"
            f"interpolation=cubic:sense=source:eval=frame")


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
        # scaled to cover the canvas and cut to its shape (the pictures are the shape of the film, so nothing is lost but a hair), moved, then made the film's size; a picture that stays still is made
        # the film's size at once
        if plan_.motion == "still":
            parts.append(f"[{index}:v]scale={plan_.width}:{plan_.height}:force_original_aspect_ratio=increase:flags=lanczos,crop={plan_.width}:{plan_.height},setsar=1,format=yuv420p[v{index}]")
        else:
            cw, ch = _canvas(plan_)
            parts.append(f"[{index}:v]scale={cw}:{ch}:force_original_aspect_ratio=increase:flags=lanczos,crop={cw}:{ch},setsar=1,{_move(plan_, frames, index)},"
                         f"scale={plan_.width}:{plan_.height}:flags=lanczos,format=yuv420p[v{index}]")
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
