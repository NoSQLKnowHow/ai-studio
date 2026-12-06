"""The one-time conversion of Stable Audio 3.0 (`scripts/convert_stable_audio_3.py`, DESIGN.md §51.12), with nothing real behind it: the download, diffusers' converter and the network are stand-ins.

Why the script exists: Stability AI does not publish Stable Audio 3.0 in diffusers' format, so the studio loads a converted copy that a person makes once, with 10 GB of downloads and a long run.
A mistake in the script wastes that run, and a person cannot easily tell a half-made folder from a finished one. So what these tests protect, in a person's terms:
  - **it does not start what it cannot finish**: no token, not enough disk, or no diffusers to convert with end it at once, in words, before anything is downloaded;
  - **a finished folder is only ever a complete one**: the conversion goes into `<folder>.converting` and is moved into place only after the converter succeeded AND made a `model_index.json`
    (what the studio looks for), so an interrupted run never leaves a folder that looks done; an earlier folder is kept under another name, never deleted;
  - **running it again is safe**: a folder that is already done is left alone and nothing is downloaded;
  - **the converter is the one that matches the diffusers that will load the result**, is checked to be a converter before it is run, and is given the text encoder Stability bundles (the
    default one is gated separately, by Google), the config that came with the checkpoint, and the output folder;
  - **every failure comes out as words that say what to do** (accept the terms, set the token, free the disk), not as a traceback.

The words and the rule that decide whether a model is offered are in `test_music_models.py`; this file is only the script.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from studio import musicmodels as M

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "convert_stable_audio_3.py"
GB = 1_000_000_000


@pytest.fixture(scope="module")
def C():
    """The script, loaded as a module (it is a program, not a package)."""
    spec = importlib.util.spec_from_file_location("convert_stable_audio_3", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def world(C, tmp_path, monkeypatch):
    """A run with every outside thing replaced: diffusers 0.40.0 is "installed", there is room on the disk, the download hands back files made here, diffusers' converter is fetched into a
    file, and "running" the converter makes the folder it was asked to (or fails, or makes nothing). What each stand-in was asked is recorded in `seen`."""
    seen = SimpleNamespace(downloads=[], fetched=[], converter_runs=[], outcome="ok")
    monkeypatch.setitem(sys.modules, "diffusers", SimpleNamespace(__version__="0.40.0"))
    monkeypatch.setattr(C, "check_disk", lambda folder, free_bytes=None: None)

    def download(source, token):
        seen.downloads.append((source, token))
        folder = tmp_path / "cache"
        (folder / C.ENCODER_DIR).mkdir(parents=True, exist_ok=True)
        for name in ("model.safetensors", "model_config.json", f"{C.ENCODER_DIR}/config.json"):
            (folder / name).write_text("x")
        return folder / "model.safetensors", folder / "model_config.json", folder / C.ENCODER_DIR

    def fetch(ref, dest, opener=None):
        seen.fetched.append(ref)
        dest.write_text("# a converter")
        return dest

    def run(command, env):
        seen.converter_runs.append((command, env))
        out = Path(command[command.index("--output_dir") + 1])
        if seen.outcome == "ok":
            out.mkdir(parents=True)
            (out / "model_index.json").write_text("{}")
            return 0
        if seen.outcome == "fails":
            out.mkdir(parents=True)  # a half-made folder, as a converter that dies leaves
            return 1
        return 0  # "silent": says it succeeded and made nothing

    monkeypatch.setattr(C, "download_source", download)
    monkeypatch.setattr(C, "fetch_converter", fetch)
    monkeypatch.setattr(C, "run_converter", run)
    return seen


def run_script(C, tmp_path, *extra, env=None):
    """`main` as the command line calls it, into a folder under tmp_path, with the token in the environment unless the test says otherwise."""
    out = tmp_path / "out" / "stable-audio-3-diffusers"
    import os

    saved = dict(os.environ)
    os.environ.pop("HF_TOKEN", None)
    os.environ.pop("HUGGING_FACE_HUB_TOKEN", None)
    os.environ.update({"HF_TOKEN": "hf_test"} if env is None else env)
    try:
        return C.main(["--out", str(out), *extra]), out
    finally:
        os.environ.clear()
        os.environ.update(saved)


# ------------------------------------------------------------------------------------------------ the small rules
def test_the_default_folder_is_the_one_the_studio_looks_in(C):
    assert C.DEFAULT_OUT == M.CONVERTED_STABLE_AUDIO, "the script writes where the studio reads, or a finished conversion would not turn the model on"
    assert C.SOURCE == "stabilityai/stable-audio-3-medium" and C.ENCODER_DIR == "t5gemma-b-b-ul2"


def test_the_default_output_is_the_containers_models_folder_only_where_there_is_one(C, tmp_path):
    assert C.default_out(str(tmp_path)) == Path(M.CONVERTED_STABLE_AUDIO), "inside the container /models exists"
    assert C.default_out(str(tmp_path / "no-such-folder")) == Path("stable-audio-3-diffusers"), "elsewhere: a folder here, and never a guess at a system path"


@pytest.mark.parametrize("version, ref", [("0.40.0", "v0.40.0"), ("0.41.2", "v0.41.2"), ("0.41.0.dev0", "main"), ("", "main"), ("  0.40.0 ", "v0.40.0")])
def test_the_converter_is_the_one_of_the_installed_diffusers(C, version, ref):
    assert C.converter_ref(version) == ref
    assert C.converter_url("v0.40.0") == "https://raw.githubusercontent.com/huggingface/diffusers/v0.40.0/scripts/convert_stable_audio_3_to_diffusers.py"


def test_the_converter_is_given_the_bundled_encoder_the_config_and_the_output_folder(C):
    command = C.converter_command("py", Path("/t/conv.py"), Path("/c/model.safetensors"), Path("/c/model_config.json"), Path("/c/t5gemma-b-b-ul2"), Path("/o/x.converting"), "float32", False)
    assert command[:2] == ["py", "/t/conv.py"]
    pairs = dict(zip(command[2::2], command[3::2]))
    assert pairs == {"--checkpoint_path": "/c/model.safetensors", "--model_config_path": "/c/model_config.json", "--text_encoder_repo": "/c/t5gemma-b-b-ul2",
                     "--output_dir": "/o/x.converting", "--dtype": "float32"}, "the text encoder is the LOCAL bundled copy: the converter's default is gated separately, by Google"
    assert "--skip_sanity_check" not in command
    assert C.converter_command("py", Path("c.py"), Path("a"), Path("b"), Path("c"), Path("d"), "float16", True)[-1] == "--skip_sanity_check"


def test_the_token_is_read_by_the_names_the_libraries_accept(C):
    assert C.token_from({"HF_TOKEN": " hf_a "}) == "hf_a" and C.token_from({"HUGGING_FACE_HUB_TOKEN": "hf_b"}) == "hf_b" and C.token_from({}) == ""
    assert C.token_from({"HF_TOKEN": "", "HUGGING_FACE_HUB_TOKEN": "hf_c"}) == "hf_c"


def test_not_enough_disk_ends_the_run_before_the_download_with_the_numbers(C, tmp_path):
    with pytest.raises(C.Stop) as info:
        C.check_disk(tmp_path / "deep" / "not" / "yet" / "made", free_bytes=12 * GB)
    assert info.value.code == C.ENVIRONMENT and "12 GB free" in info.value.message and "25 GB" in info.value.message and "--out" in info.value.message
    C.check_disk(tmp_path, free_bytes=25 * GB)  # exactly enough is enough
    C.check_disk(tmp_path / "deep" / "not" / "yet" / "made")  # a folder that is not made yet is judged by the disk it will be on (the real free space of this machine: must not fail on a path)


def test_the_plan_says_what_will_be_done_and_what_it_needs(C):
    words = "\n".join(C.plan_words(C.SOURCE, Path("/models/sa3"), "v0.40.0", "float32", False, None))
    assert "HF_TOKEN" in words and "9.2 GB" in words and "t5gemma-b-b-ul2" in words and "v0.40.0/scripts/convert_stable_audio_3_to_diffusers.py" in words and "/models/sa3.converting" in words
    assert "without the converter's own check" in "\n".join(C.plan_words(C.SOURCE, Path("/o"), "main", "float16", True, None))
    assert "the file /my/converter.py" in "\n".join(C.plan_words(C.SOURCE, Path("/o"), "main", "float32", False, Path("/my/converter.py")))


# ------------------------------------------------------------------------------------------------ the converter is fetched and checked
class Response:
    def __init__(self, body: str):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body.encode("utf-8")


def test_the_converter_is_saved_only_when_it_is_one(C, tmp_path):
    good = "import argparse\nparser.add_argument('--checkpoint_path')\ndef convert(args):\n    pass\n"
    assert C.fetch_converter("v0.40.0", tmp_path / "c.py", opener=lambda url, timeout: Response(good)).read_text() == good
    with pytest.raises(C.Stop, match="did not give diffusers' converter"):
        C.fetch_converter("v0.40.0", tmp_path / "bad.py", opener=lambda url, timeout: Response("<html>404: Not Found</html>"))
    assert not (tmp_path / "bad.py").exists(), "an error page is never saved where it could be run"


def test_a_converter_that_cannot_be_fetched_says_how_to_bring_one(C, tmp_path):
    def broken(url, timeout):
        raise OSError("name resolution failed")

    with pytest.raises(C.Stop) as info:
        C.fetch_converter("v0.40.0", tmp_path / "c.py", opener=broken)
    assert info.value.code == C.DOWNLOAD_FAILED and "--converter-file" in info.value.message and "raw.githubusercontent.com" in info.value.message


# ------------------------------------------------------------------------------------------------ the download, in words
def hub(monkeypatch, *, raises=None, folder=None):
    def snapshot_download(repo_id, allow_patterns, token):
        if raises:
            raise raises
        return str(folder)

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=snapshot_download))


@pytest.mark.parametrize("text", ["401 Client Error: Unauthorized", "403 Forbidden", "Cannot access gated repo", "Access to model stabilityai/x is restricted"])
def test_a_refusal_by_the_hub_says_to_accept_the_terms_and_check_the_token(C, monkeypatch, text):
    hub(monkeypatch, raises=OSError(text))
    with pytest.raises(C.Stop) as info:
        C.download_source(C.SOURCE, "hf_x")
    assert info.value.code == C.DOWNLOAD_FAILED and "accept the terms" in info.value.message and "HF_TOKEN" in info.value.message and f"huggingface.co/{C.SOURCE}" in info.value.message


def test_any_other_download_failure_says_that_running_it_again_carries_on(C, monkeypatch):
    hub(monkeypatch, raises=ConnectionError("connection reset"))
    with pytest.raises(C.Stop) as info:
        C.download_source(C.SOURCE, "hf_x")
    assert info.value.code == C.DOWNLOAD_FAILED and "connection reset" in info.value.message and "carries on" in info.value.message and "accept the terms" not in info.value.message


def test_a_repository_that_is_not_laid_out_as_expected_is_said_so_not_run(C, monkeypatch, tmp_path):
    (tmp_path / "snap").mkdir()
    (tmp_path / "snap" / "model.safetensors").write_text("x")  # the config and the text encoder are missing
    hub(monkeypatch, folder=tmp_path / "snap")
    with pytest.raises(C.Stop, match="model_config.json, t5gemma-b-b-ul2/config.json"):
        C.download_source(C.SOURCE, "hf_x")


# ------------------------------------------------------------------------------------------------ the whole run
def test_a_dry_run_says_what_it_would_do_and_does_nothing(C, world, tmp_path, capsys):
    code, out = run_script(C, tmp_path, "--dry-run")
    assert code == 0 and not out.exists() and not out.parent.exists() and world.downloads == [] and world.converter_runs == []
    shown = capsys.readouterr().out
    assert "--dry-run: nothing was downloaded or written" in shown and "v0.40.0" in shown


def test_without_a_token_it_stops_before_anything_is_downloaded_and_says_where_to_put_one(C, world, tmp_path, capsys):
    code, out = run_script(C, tmp_path, env={})
    assert code == C.ENVIRONMENT and world.downloads == [] and not out.parent.exists()
    error = capsys.readouterr().err
    assert "HF_TOKEN" in error and ".env" in error and "docker compose up -d" in error


def test_without_diffusers_it_stops_and_says_to_run_it_in_the_container(C, world, tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "diffusers", None)  # importing it now raises ImportError
    code, _ = run_script(C, tmp_path)
    assert code == C.ENVIRONMENT and world.downloads == [] and "inside the studio's container" in capsys.readouterr().err


def test_a_run_ends_with_a_finished_folder_and_nothing_half_made(C, world, tmp_path, capsys):
    code, out = run_script(C, tmp_path)
    assert code == 0 and (out / "model_index.json").is_file(), "the folder the studio looks for"
    assert not out.with_name(out.name + ".converting").exists(), "it was moved into place, not copied"
    assert world.downloads == [(C.SOURCE, "hf_test")] and world.fetched == ["v0.40.0"], "the converter is the installed diffusers' own tag"
    [(command, env)] = world.converter_runs
    assert command[command.index("--output_dir") + 1].endswith(".converting"), "the converter writes into the partial folder, never straight into the real one"
    assert env["HF_TOKEN"] == "hf_test"
    shown = capsys.readouterr().out
    assert "Done:" in shown and "reload the page" in shown and "Nothing in .env needs to change" not in shown.replace("Nothing in .env needs to change (except", ""), "another folder is told to be named in .env"


def test_running_it_again_leaves_a_finished_folder_alone_and_downloads_nothing(C, world, tmp_path, capsys):
    run_script(C, tmp_path)
    world.downloads.clear()
    world.converter_runs.clear()
    code, out = run_script(C, tmp_path)
    assert code == 0 and world.downloads == [] and world.converter_runs == []
    assert "already converted: nothing to do" in capsys.readouterr().out


def test_a_converter_that_fails_leaves_no_finished_folder_and_says_so(C, world, tmp_path, capsys):
    world.outcome = "fails"
    code, out = run_script(C, tmp_path)
    assert code == C.CONVERSION_FAILED and not out.exists(), "a failed run must not leave a folder the studio would take for a finished one"
    assert out.with_name(out.name + ".converting").is_dir(), "the half-made folder is kept for looking at"
    assert "exit code 1" in capsys.readouterr().err


def test_a_converter_that_says_it_succeeded_but_made_nothing_is_not_believed(C, world, tmp_path, capsys):
    world.outcome = "silent"
    code, out = run_script(C, tmp_path)
    assert code == C.CONVERSION_FAILED and not out.exists() and "without making a model_index.json" in capsys.readouterr().err


def test_the_next_run_clears_what_an_interrupted_one_left_and_goes_on(C, world, tmp_path):
    world.outcome = "fails"
    run_script(C, tmp_path)
    world.outcome = "ok"
    code, out = run_script(C, tmp_path)
    assert code == 0 and (out / "model_index.json").is_file()


def test_force_converts_again_and_keeps_the_old_folder_under_another_name(C, world, tmp_path, capsys):
    run_script(C, tmp_path)
    (tmp_path / "out" / "stable-audio-3-diffusers" / "marker.txt").write_text("the old one")
    code, out = run_script(C, tmp_path, "--force")
    assert code == 0 and (out / "model_index.json").is_file() and not (out / "marker.txt").exists(), "the new one is in place"
    [kept] = [path for path in out.parent.iterdir() if ".old-" in path.name]
    assert (kept / "marker.txt").read_text() == "the old one", "the old folder is renamed, never deleted"
    assert "is kept as" in capsys.readouterr().out


def test_a_converter_file_of_your_own_is_used_and_nothing_is_fetched(C, world, tmp_path):
    mine = tmp_path / "mine.py"
    mine.write_text("# my copy")
    code, out = run_script(C, tmp_path, "--converter-file", str(mine))
    assert code == 0 and world.fetched == [] and world.converter_runs[0][0][1] == str(mine)
    code, _ = run_script(C, tmp_path, "--force", "--converter-file", str(tmp_path / "missing.py"))
    assert code == C.BAD_ARGUMENTS


def test_a_token_under_the_older_name_reaches_the_converter_under_the_usual_one(C, world, tmp_path):
    # HUGGING_FACE_HUB_TOKEN is still accepted; the converter's process is handed the token as HF_TOKEN either way, so nothing it loads depends on which name the person used
    code, _ = run_script(C, tmp_path, env={"HUGGING_FACE_HUB_TOKEN": "hf_old_name"})
    assert code == 0 and world.downloads[0][1] == "hf_old_name" and world.converter_runs[0][1]["HF_TOKEN"] == "hf_old_name"


def test_the_skip_check_and_dtype_options_reach_the_converter(C, world, tmp_path):
    run_script(C, tmp_path, "--dtype", "float16", "--skip-check")
    [(command, _)] = world.converter_runs
    assert command[command.index("--dtype") + 1] == "float16" and command[-1] == "--skip_sanity_check"


def test_another_folder_is_told_to_be_named_in_env(C, world, tmp_path, capsys):
    run_script(C, tmp_path)  # (the folder under tmp_path is not the default one)
    assert "except STUDIO_MUSIC_MODEL_STABLE_AUDIO=" in capsys.readouterr().out
