"""Making a film from pictures (`studio/film.py`, DESIGN.md §56): the plan, the exact command, and a real ffmpeg run on tiny pictures.

What these protect, in a person's terms:
  - **the film has the shape of the pictures, at a size H.264 accepts** (even sides, at most 1280 on the long side), and the plan refuses numbers that would make a bad film in words that say
    what is allowed (a cross-fade as long as the picture, a move that does not exist);
  - **the command is the one that was designed**: each picture looped for its time, moved, joined by cross-fades that start where the arithmetic says, the music cut to the film's length and
    faded, and nothing the person typed ever reaches a shell (the command is a list);
  - **a film is finished or it is not there**: it is written to a `.part` name and moved into place only when ffmpeg succeeded; a failed or interrupted run leaves no file that looks done, and
    ffmpeg's own words are kept, because they say what is wrong;
  - **it really plays**: with a real ffmpeg, the file that comes out has the planned size and length, a video stream, and an audio stream exactly when there is a soundtrack.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path

import pytest
from PIL import Image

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


def test_each_picture_is_scaled_to_twice_the_film_cut_to_its_shape_and_moved(tmp_path):
    g = graph(command(tmp_path)[0])
    assert g.count("scale=2560:1440:force_original_aspect_ratio=increase,crop=2560:1440,setsar=1,zoompan=") == 3
    assert "s=1280x720:fps=25" in g and ",format=yuv420p[v0]" in g


def test_a_push_goes_in_over_the_whole_time_and_a_drift_alternates_its_way(tmp_path):
    push = graph(command(tmp_path, motion="push")[0])
    assert "z='min(1+0.0015000*on,1.15)'" in push and ":d=1:" in push  # (0.15 over the 100 frames a picture is shown; one frame out for each frame in)
    drift = graph(command(tmp_path, motion="drift")[0])
    first, second = [part for part in drift.split(";") if part.startswith("[0:v]") or part.startswith("[1:v]")]
    assert "x='(iw-iw/zoom)*on/100'" in first and "x='(iw-iw/zoom)-(iw-iw/zoom)*on/100'" in second  # left to right, then right to left
    still = graph(command(tmp_path, motion="still")[0])
    assert "zoompan=z=1:d=1:s=1280x720:fps=25" in still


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
