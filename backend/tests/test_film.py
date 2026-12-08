"""Making a film from pictures (`studio/film.py`, DESIGN.md §56): the plan, the exact command, and a real ffmpeg run on tiny pictures.

What these protect, in a person's terms:
  - **the film has the shape of the pictures, at a size H.264 accepts** (even sides, at most 1280 on the long side), and the plan refuses numbers that would make a bad film in words that say
    what is allowed (a cross-fade as long as the picture, a move that does not exist);
  - **the command is the one that was designed**: each picture looped for its time, moved, joined by cross-fades that start where the arithmetic says, the music cut to the film's length and
    faded, and nothing the person typed ever reaches a shell (the command is a list);
  - **a film is finished or it is not there**: it is written to a `.part` name and moved into place only when ffmpeg succeeded; a failed or interrupted run leaves no file that looks done, and
    ffmpeg's own words are kept, because they say what is wrong;
  - **it really plays**: with a real ffmpeg, the file that comes out has the planned size and length, a video stream, and an audio stream exactly when there is a soundtrack;
  - **the move is smooth** (DESIGN.md §56.6): with a real ffmpeg, a marker in a picture follows its path to within a few hundredths of a pixel, and the picture really goes in (or across) by the
    distance and the way it should. The 1.32 film shook: the move was made of whole-pixel steps (`zoompan`), and a marker strayed 0.7 px from its path.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from studio import film as F

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def picture(path: Path, color=(200, 30, 30), size=(128, 72)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def pictures(tmp_path, n=3):
    return [picture(tmp_path / f"p{i}.png", (60 * i + 30, 100, 150)) for i in range(n)]


def tone(path: Path, seconds=6.0) -> Path:
    """A silent WAV of the length asked for (the content does not matter to what is tested: that it is cut, faded and muxed)."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(22050)
        out.writeframes(b"\x00\x00" * 2 * int(22050 * seconds))
    return path


# ---------------------------------------------------------------------------------------------------------------- the size
@pytest.mark.parametrize("picture_size, expected", [
    ((2752, 1536), (1280, 714)), ((1536, 2752), (714, 1280)), ((2048, 2048), (1280, 1280)), ((1376, 768), (1280, 714)),
    ((640, 360), (640, 360)), ((641, 361), (642, 362)), ((1, 1), (2, 2)),
])
def test_the_film_has_the_pictures_shape_at_a_size_h264_takes(picture_size, expected):
    assert F.film_size(*picture_size) == expected
    assert all(side % 2 == 0 and side <= F.LONG_SIDE for side in expected)


def test_a_plan_has_the_length_the_arithmetic_says():
    p = F.plan((1536, 864), 5, 4.0, 0.8, "push")
    assert (p.width, p.height, p.scenes) == (1280, 720, 5)
    assert p.total == pytest.approx(5 * 4.0 - 4 * 0.8)  # (every cross-fade is an overlap of two pictures)
    assert F.plan((100, 100), 2, 2.0, 0.3, "still").total == pytest.approx(3.7)


@pytest.mark.parametrize("args, words", [
    ((1, 4.0, 0.8, "push"), "A film has 2 to 8 pictures; this one has 1."),
    ((9, 4.0, 0.8, "push"), "A film has 2 to 8 pictures; this one has 9."),
    ((3, 1.0, 0.5, "push"), "Each picture is shown for 2 to 10 seconds; this one says 1."),
    ((3, 11.0, 0.5, "push"), "Each picture is shown for 2 to 10 seconds; this one says 11."),
    ((3, 4.0, 0.1, "push"), "The cross-fade is 0.3 to 1.5 seconds; this one says 0.1."),
    ((3, 4.0, 2.0, "push"), "The cross-fade is 0.3 to 1.5 seconds; this one says 2."),
    ((3, 2.0, 1.0, "push"), "must be less than half the time a picture is shown (2 s)"),
    ((3, 4.0, 0.8, "spin"), "The move is one of: push, drift, still."),
])
def test_a_plan_that_would_make_a_bad_film_is_refused_in_words(args, words):
    with pytest.raises(F.FilmError) as caught:
        F.plan((1280, 720), *args)
    assert words in caught.value.message


# ---------------------------------------------------------------------------------------------------------------- the command
def command(tmp_path, n=3, motion="push", soundtrack=None, seconds=4.0, fade=0.8):
    p = F.plan((1280, 720), n, seconds, fade, motion)
    return F.build_command("ffmpeg", pictures(tmp_path, n), tmp_path / "out.mp4.part", p, soundtrack), p


def graph(cmd) -> str:
    return cmd[cmd.index("-filter_complex") + 1]


def test_each_picture_is_looped_for_its_time_and_the_command_is_a_list(tmp_path):
    cmd, _ = command(tmp_path)
    assert isinstance(cmd, list) and cmd[:6] == ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    inputs = [cmd[i + 1:i + 8] for i, token in enumerate(cmd) if token == "-loop"]
    assert len(inputs) == 3 and all(chunk[:6] == ["1", "-framerate", "25", "-t", "4.000", "-i"] for chunk in inputs)
    assert cmd[-3:] == ["-f", "mp4", str(tmp_path / "out.mp4.part")] and "-movflags" in cmd and "+faststart" in cmd


def test_the_cross_fades_start_where_the_arithmetic_says(tmp_path):
    cmd, _ = command(tmp_path, n=4, seconds=4.0, fade=0.8)
    g = graph(cmd)
    for index, offset in ((1, "3.200"), (2, "6.400"), (3, "9.600")):  # each picture starts a picture's time less one cross-fade after the one before
        assert f"xfade=transition=fade:duration=0.800:offset={offset}[x{index}]" in g
    assert g.count("xfade") == 3 and cmd[cmd.index("-map") + 1] == "[x3]"
    assert cmd[cmd.index("-t", cmd.index("-map")) + 1] == "13.600"  # the film is cut to its planned length (4 x 4 - 3 x 0.8)


def test_each_picture_is_scaled_to_the_canvas_cut_to_its_shape_moved_and_made_the_films_size(tmp_path):
    g = graph(command(tmp_path)[0])
    assert F.CANVAS == 1.5 and F._canvas(F.plan((1536, 864), 3, 4.0, 0.8, "push")) == (1920, 1080)  # (one and a half times 1280 x 720)
    assert g.count("scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080,setsar=1,perspective=") == 3
    assert g.count(",scale=1280:720:flags=lanczos,format=yuv420p[v") == 3  # and made the film's size AFTER the move, with a filter that looks at every pixel it takes in


def test_the_move_is_made_in_fractions_of_a_pixel_and_not_in_whole_pixels(tmp_path):
    """The shake of the 1.32 film: `zoompan` cuts whole pixels. `perspective` takes its corners as expressions of the frame, per frame, and samples between pixels with a cubic filter."""
    for motion in ("push", "drift"):
        g = graph(command(tmp_path, motion=motion)[0])
        assert "zoompan" not in g
        assert g.count("perspective=") == 3 and g.count(":interpolation=cubic:sense=source:eval=frame") == 3


def test_a_push_goes_in_over_the_whole_time_and_a_drift_alternates_its_way(tmp_path):
    push = graph(command(tmp_path, motion="push")[0])
    assert "min(1+0.0015000*on,1.15)" in push  # (0.15 over the 100 frames a picture is shown)
    assert "x0='W/2-W/(2*min(1+0.0015000*on,1.15))'" in push and "x1='W/2+W/(2*min(1+0.0015000*on,1.15))'" in push  # the window is the middle of the picture, 1/zoom of it
    drift = graph(command(tmp_path, motion="drift")[0])
    first, second = [part for part in drift.split(";") if part.startswith("[0:v]") or part.startswith("[1:v]")]
    assert "x0='(W-W/1.12)*(on/100)'" in first and "x0='(W-W/1.12)*(1-on/100)'" in second  # left to right, then right to left
    still = graph(command(tmp_path, motion="still")[0])
    assert "perspective" not in still and "scale=1280:720:force_original_aspect_ratio=increase:flags=lanczos,crop=1280:720,setsar=1,format=yuv420p[v0]" in still  # (it is made the film's size at once)


def test_a_soundtrack_is_cut_to_the_films_length_and_faded_in_and_out(tmp_path):
    cmd, plan_ = command(tmp_path, soundtrack=tmp_path / "music.wav")
    assert cmd.count("-i") == 4 and cmd[cmd.index(str(tmp_path / "music.wav")) - 1] == "-i"  # (three pictures, then the music)
    g = graph(cmd)
    assert f"[3:a]atrim=0:{plan_.total:.3f},asetpts=PTS-STARTPTS,afade=t=in:st=0:d=1,afade=t=out:st={plan_.total - 2:.3f}:d=2[a]" in g
    assert cmd.count("-map") == 2 and "[a]" in cmd and "-c:a" in cmd and cmd[cmd.index("-c:a") + 1] == "aac"


def test_without_a_soundtrack_there_is_no_audio_at_all(tmp_path):
    cmd, _ = command(tmp_path)
    assert "-c:a" not in cmd and cmd.count("-map") == 1 and "[a]" not in graph(cmd)


def test_the_command_refuses_a_number_of_pictures_that_is_not_the_plans(tmp_path):
    p = F.plan((1280, 720), 3, 4.0, 0.8, "push")
    with pytest.raises(F.FilmError, match="planned for 3 pictures and has 2"):
        F.build_command("ffmpeg", pictures(tmp_path, 2), tmp_path / "o.part", p)


def test_a_path_with_spaces_and_odd_characters_is_one_argument(tmp_path):
    odd = tmp_path / "my pictures; rm -rf"
    odd.mkdir()
    p = F.plan((128, 72), 2, 2.0, 0.5, "still")
    cmd = F.build_command("ffmpeg", [picture(odd / "a b.png"), picture(odd / "c'd.png")], odd / "o.part", p)
    assert str(odd / "a b.png") in cmd and str(odd / "c'd.png") in cmd


# ---------------------------------------------------------------------------------------------------------------- running it (a stand-in for ffmpeg)
class Done:
    def __init__(self, code=0, err=b""):
        self.returncode, self.stderr = code, err


def fake_run(monkeypatch, *, code=0, err=b"", write=True, raises=None):
    seen = {}

    def run(cmd, capture_output, timeout, check):
        seen["cmd"], seen["timeout"] = cmd, timeout
        if raises:
            raise raises
        if write:
            Path(cmd[-1]).write_bytes(b"not really a film")
        return Done(code, err)

    monkeypatch.setattr(subprocess, "run", run)
    return seen


def test_a_finished_film_is_moved_into_place_and_its_size_returned(tmp_path, monkeypatch):
    seen = fake_run(monkeypatch)
    p = F.plan((128, 72), 3, 2.0, 0.5, "push")
    out = tmp_path / "film" / "film.mp4"
    assert F.make_film("ffmpeg", pictures(tmp_path), out, p) == len(b"not really a film")
    assert out.read_bytes() == b"not really a film" and not list(out.parent.glob("*.part")) and seen["cmd"][-1].endswith("film.mp4.part")


def test_a_failed_run_leaves_no_film_and_keeps_ffmpegs_words(tmp_path, monkeypatch):
    fake_run(monkeypatch, code=1, err=b"[png @ 0x1] broken file\n" + b"x" * 1000)
    p = F.plan((128, 72), 3, 2.0, 0.5, "push")
    out = tmp_path / "film.mp4"
    with pytest.raises(F.FilmError) as caught:
        F.make_film("ffmpeg", pictures(tmp_path), out, p)
    assert "exit code 1" in caught.value.message and "x" * 300 in caught.value.message and "x" * 401 not in caught.value.message  # (ffmpeg's words, the last 400 characters of them)
    assert not out.exists() and not list(tmp_path.glob("*.part")) and "ffmpeg's own" in caught.value.hint


def test_a_run_that_says_ok_and_made_nothing_is_not_a_film(tmp_path, monkeypatch):
    fake_run(monkeypatch, write=False)
    with pytest.raises(F.FilmError, match="could not make the film"):
        F.make_film("ffmpeg", pictures(tmp_path), tmp_path / "film.mp4", F.plan((128, 72), 3, 2.0, 0.5, "push"))
    assert not (tmp_path / "film.mp4").exists()


def test_an_ffmpeg_that_is_not_there_says_where_to_look(tmp_path, monkeypatch):
    fake_run(monkeypatch, raises=FileNotFoundError())
    with pytest.raises(F.FilmError) as caught:
        F.make_film("ffmpeg", pictures(tmp_path), tmp_path / "film.mp4", F.plan((128, 72), 3, 2.0, 0.5, "push"))
    assert "could not be run" in caught.value.message and "STUDIO_VIDEO_FFMPEG" in caught.value.hint


def test_a_run_that_takes_too_long_is_stopped_and_leaves_nothing(tmp_path, monkeypatch):
    fake_run(monkeypatch, raises=subprocess.TimeoutExpired("ffmpeg", 1))
    (tmp_path / "film.mp4.part").write_bytes(b"half")
    with pytest.raises(F.FilmError, match="did not finish in"):
        F.make_film("ffmpeg", pictures(tmp_path), tmp_path / "film.mp4", F.plan((128, 72), 3, 2.0, 0.5, "push"), timeout=60)
    assert not list(tmp_path.glob("film.mp4*"))


def test_a_missing_picture_or_track_is_told_before_anything_runs(tmp_path, monkeypatch):
    seen = fake_run(monkeypatch)
    files = pictures(tmp_path)
    files[1].unlink()
    with pytest.raises(F.FilmError) as caught:
        F.make_film("ffmpeg", files, tmp_path / "film.mp4", F.plan((128, 72), 3, 2.0, 0.5, "push"))
    assert "p1.png" in caught.value.message and "cmd" not in seen
    with pytest.raises(F.FilmError, match="music.wav"):
        F.make_film("ffmpeg", pictures(tmp_path), tmp_path / "film.mp4", F.plan((128, 72), 3, 2.0, 0.5, "push"), tmp_path / "music.wav")


# ---------------------------------------------------------------------------------------------------------------- a real ffmpeg
def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)], capture_output=True, check=True)
    return json.loads(out.stdout)


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg and ffprobe")
@pytest.mark.parametrize("motion", F.MOTIONS)
def test_a_real_film_has_the_planned_size_and_length_and_no_audio(tmp_path, motion):
    p = F.plan((128, 72), 3, 2.0, 0.5, motion)
    out = tmp_path / "film.mp4"
    size = F.make_film("ffmpeg", pictures(tmp_path), out, p)
    info = probe(out)
    video = [s for s in info["streams"] if s["codec_type"] == "video"]
    assert size == out.stat().st_size > 0 and len(video) == 1 and not [s for s in info["streams"] if s["codec_type"] == "audio"]
    assert (video[0]["width"], video[0]["height"], video[0]["codec_name"], video[0]["pix_fmt"]) == (128, 72, "h264", "yuv420p")
    assert float(info["format"]["duration"]) == pytest.approx(p.total, abs=0.15)  # 3 x 2 - 2 x 0.5 = 5 s


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg and ffprobe")
def test_a_real_film_with_music_has_an_audio_stream_cut_to_the_films_length(tmp_path):
    p = F.plan((128, 72), 2, 2.0, 0.5, "push")
    out = tmp_path / "film.mp4"
    F.make_film("ffmpeg", pictures(tmp_path, 2), out, p, tone(tmp_path / "music.wav", seconds=30.0))  # (a track much longer than the film)
    info = probe(out)
    assert [s["codec_name"] for s in info["streams"] if s["codec_type"] == "audio"] == ["aac"]
    assert float(info["format"]["duration"]) == pytest.approx(p.total, abs=0.2)  # 3.5 s: the track was cut, the film was not stretched


def test_a_picture_that_cannot_be_read_is_told_before_ffmpeg_runs_and_leaves_nothing(tmp_path, monkeypatch):
    """Found by running the real ffmpeg on a broken picture: with `-loop 1` it asks for the same frame again and never stops, until the timeout. So each picture is opened first."""
    seen = fake_run(monkeypatch)
    files = pictures(tmp_path, 2)
    files[0].write_bytes(b"this is not a png")
    with pytest.raises(F.FilmError) as caught:
        F.make_film("ffmpeg", files, tmp_path / "film.mp4", F.plan((128, 72), 2, 2.0, 0.5, "push"))
    assert "cannot be read: p0.png" in caught.value.message and "Make that scene again" in caught.value.hint
    assert "cmd" not in seen and not list(tmp_path.glob("film.mp4*"))


# ---------------------------------------------------------------------------------------------------------------- the move is smooth (DESIGN.md section 56.6)
# A picture of bright disks on a dark ground is made into a film with a REAL ffmpeg, every frame is read back, and each disk's centre is found in every frame to a fraction of a pixel (its
# brightness-weighted centre, in a window that follows it). A smooth move puts every disk on a straight path at an even speed (the zoom grows evenly, and a disk's place is the centre plus its
# distance from it times the zoom). What is measured is how far each disk strays from that path and how much its speed changes from one frame to the next; and, so that "smooth because it does not
# move" cannot pass, how far it went, and which way.
MARK_W, MARK_H = 1536, 1024  # the shape and size of a picture the image model makes
MARKS = [(-560, -300), (-300, 200), (260, -250), (540, 280), (60, 330)]  # where the disks are, from the middle of the picture, in its pixels


def marked_picture(path: Path) -> Path:
    big = Image.new("L", (MARK_W * 4, MARK_H * 4), 20)  # drawn four times the size and made smaller, so that the disks' edges are soft and their centres can be found to a fraction of a pixel
    draw = ImageDraw.Draw(big)
    for dx, dy in MARKS:
        cx, cy, r = (MARK_W / 2 + dx) * 4, (MARK_H / 2 + dy) * 4, 14 * 4
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=235)
    big.resize((MARK_W, MARK_H), Image.LANCZOS).convert("RGB").save(path)
    return path


def read_frames(video: Path, plan_: F.FilmPlan) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", "format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, plan_.height, plan_.width).astype(np.float64)


def follow(frames: np.ndarray, start: tuple[float, float]) -> np.ndarray:
    """A disk's centre in every frame, from where it is in the first (a window that follows it, so that it is never cut off); a disk that leaves the picture ends its own path."""
    cx, cy = start
    path = []
    for frame in frames:
        x0, y0 = int(round(cx)) - 40, int(round(cy)) - 40
        window = frame[max(y0, 0):y0 + 80, max(x0, 0):x0 + 80]
        weight = np.clip(window - 60.0, 0, None)
        total = weight.sum()
        if total == 0:
            break
        ys, xs = np.mgrid[0:window.shape[0], 0:window.shape[1]]
        cx, cy = (xs * weight).sum() / total + max(x0, 0), (ys * weight).sum() / total + max(y0, 0)
        path.append((cx, cy))
    return np.array(path)


def roughness(path: np.ndarray) -> tuple[float, float, float]:
    """(rms distance from the straight path, the largest distance, the largest change of speed between two frames), in pixels of the film."""
    t = np.arange(len(path))
    off = np.concatenate([path[:, axis] - np.polyval(np.polyfit(t, path[:, axis], 1), t) for axis in (0, 1)])
    return float(np.sqrt((off ** 2).mean())), float(np.abs(off).max()), float(np.abs(np.diff(np.diff(path, axis=0), axis=0)).max())


def film_of_marks(tmp_path, motion: str) -> tuple[np.ndarray, F.FilmPlan]:
    pics = [marked_picture(tmp_path / "a.png"), marked_picture(tmp_path / "b.png")]
    plan_ = F.plan((MARK_W, MARK_H), 2, 2.0, 0.3, motion)  # two pictures of two seconds (50 frames), a cross-fade of 8 frames between them
    out = tmp_path / "marks.mp4"
    F.make_film(shutil.which("ffmpeg"), pics, out, plan_)
    return read_frames(out, plan_), plan_


# The measured values (rms / largest distance / largest change of speed), of the 1.32 film (`zoompan`, twice the size): 0.31 / 0.74 / 1.53 px; of this one: 0.016 / 0.055 / 0.12 px. The limits are
# a few times what is measured now and a few times under what shook.
SMOOTH_RMS, SMOOTH_WORST, SMOOTH_SPEED = 0.05, 0.12, 0.30


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg and ffprobe")
def test_a_push_is_smooth_and_really_goes_in_by_the_distance_it_should(tmp_path):
    frames, plan_ = film_of_marks(tmp_path, "push")
    each = int(round(plan_.seconds * F.FPS))  # frames of the first picture
    first = frames[: each - int(round(plan_.fade * F.FPS))]  # (before the cross-fade starts)
    scale = plan_.width / MARK_W
    for dx, dy in MARKS:
        path = follow(first, (plan_.width / 2 + dx * scale, plan_.height / 2 + dy * scale))
        assert len(path) == len(first), (dx, dy)  # (the disk stayed in the picture)
        rms, worst, speed = roughness(path)
        assert rms < SMOOTH_RMS and worst < SMOOTH_WORST and speed < SMOOTH_SPEED, (dx, dy, rms, worst, speed)
        zoom_end = 1 + F.PUSH * (len(first) - 1) / each  # the zoom the move had reached at the last frame measured
        expected = np.array([dx, dy]) * scale * (zoom_end - 1)  # it goes OUT from the middle by its distance from it times the change of zoom
        assert np.abs((path[-1] - path[0]) - expected).max() < 0.6, (dx, dy, path[-1] - path[0], expected)


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg and ffprobe")
def test_a_drift_is_smooth_and_slides_across_by_its_travel_one_way_and_then_the_other(tmp_path):
    frames, plan_ = film_of_marks(tmp_path, "drift")
    each, fade = int(round(plan_.seconds * F.FPS)), int(round(plan_.fade * F.FPS))
    width = plan_.width
    travel = (F.DRIFT_ZOOM - 1) * width  # across the whole time: the window slides over what the zoom leaves out, 12 % of the film's width

    def where(dx: float, dy: float, progress: float) -> tuple[float, float]:  # a disk's place at a point of the slide (0 = the window at the left edge of the picture)
        return ((MARK_W / 2 + dx - (MARK_W - MARK_W / F.DRIFT_ZOOM) * progress) * F.DRIFT_ZOOM * width / MARK_W, plan_.height / 2 + dy * (width / MARK_W) * F.DRIFT_ZOOM)

    measured = 0
    for name, part, first_on, sign in (("first picture, left to right", frames[: each - fade], 0, -1), ("second picture, right to left", frames[each: each + (each - fade)], fade, +1)):
        # (the second picture is on its own from frame `each` of the film: the cross-fade is over; it has been shown for `fade` frames of its own by then)
        for dx, dy in MARKS:
            p0 = first_on / each if sign < 0 else 1 - first_on / each
            p1 = (first_on + len(part) - 1) / each if sign < 0 else 1 - (first_on + len(part) - 1) / each
            start, end = where(dx, dy, p0), where(dx, dy, p1)
            if not (60 < start[0] < width - 60 and 60 < end[0] < width - 60):
                continue  # a disk that leaves the picture during the slide is not measured
            path = follow(part, start)
            assert len(path) == len(part), (name, dx, dy)
            rms, worst, speed = roughness(path)
            assert rms < SMOOTH_RMS and worst < SMOOTH_WORST and speed < SMOOTH_SPEED, (name, dx, dy, rms, worst, speed)
            net = path[-1] - path[0]
            assert abs(net[0] - (end[0] - start[0])) < 0.6 and abs(net[1]) < 0.3, (name, dx, dy, net, end[0] - start[0])  # it slid by exactly the window's travel...
            assert np.sign(net[0]) == sign and abs(net[0]) > 0.5 * travel * len(part) / each / 2, (name, dx, dy, net)  # ...and the way it should
            measured += 1
    assert measured >= 4, "too few disks stayed in the picture to say anything"
