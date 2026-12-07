"""The check script for image models (`scripts/check_image_model.py`, DESIGN.md §52.8), with nothing real behind it: Hugging Face and diffusers are stand-ins.

Why the script exists: a new image model comes out, and a person wants to know, before 30 GB of downloads, whether this diffusers can run it, what its licence is, and what to write in the
manifest. And after a rebuild they want to know that the models they already have still work. The lesson of Stable Audio 3.0 (DESIGN.md §51.12) is that a repository that is not in
diffusers' format answers a bare "404" and nobody finds out until the first real try. So what these tests protect, in a person's terms:

  - **a model that cannot run here is said so before anything is downloaded**, in words that say why (not diffusers' format; the class is not in this diffusers) and what to do about it;
  - **a model that can is described** (its licence, whether it is gated, its size, what its call takes) and **its manifest is drafted from the real signature**, not guessed, and the draft is
    one the studio itself accepts;
  - **the manifest is written where the studio looks, never over a file that is there** without --force;
  - **every failure of the network or of Hugging Face is words**: gated, not found, unreachable;
  - **`--installed` finds the model that a new diffusers broke** (a class gone, an argument gone) and a manifest of the person's that has a typo, and says which, instead of the Images tab finding out.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from studio import imagemodels as IM

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_image_model.py"


@pytest.fixture(scope="module")
def S():
    """The script, loaded as a module (it is a program, not a package)."""
    spec = importlib.util.spec_from_file_location("check_image_model", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The calls of three stand-in pipelines. FancyPipeline is what a typical new model has; the others are the ones the studio ships manifests for.
def fancy_call(self, prompt=None, height=None, width=None, num_inference_steps=30, guidance_scale=3.5, negative_prompt=None, generator=None, use_enhancer=True, flavour="plain",
               callback_on_step_end=None): ...


def z_call(self, prompt=None, height=None, width=None, num_inference_steps=50, guidance_scale=5.0, negative_prompt=None, generator=None, cfg_normalization=False,
           callback_on_step_end=None): ...


def ernie_call(self, prompt=None, negative_prompt="", height=1024, width=1024, num_inference_steps=50, guidance_scale=4.0, generator=None, use_pe=True, callback_on_step_end=None): ...


def pipeline_class(name: str, call):
    return type(name, (), {"__call__": call})


def fake_diffusers(monkeypatch, **classes):
    monkeypatch.setitem(sys.modules, "diffusers", SimpleNamespace(__version__="9.9.9", **classes))


MODEL_INDEX = {"_class_name": "FancyPipeline", "_diffusers_version": "0.43.0", "transformer": ["diffusers", "FancyTransformer"], "vae": ["diffusers", "AutoencoderKL"]}


def hub_world(S, monkeypatch, *, files=None, index=MODEL_INDEX, gated=False, licence="apache-2.0", fail=None):
    """Hugging Face, replaced: the API answer for a repository, its `model_index.json`, and any failure a test wants (`fail` is the exception for every call). Returns the list of URLs asked."""
    asked: list[str] = []
    files = files if files is not None else {"model_index.json": 400, "transformer/a.safetensors": 12_000_000_000, "vae/b.safetensors": 500_000_000}

    def hub_get(url, token):
        asked.append(url)
        if fail is not None:
            raise fail
        if "/api/models/" in url:
            return json.dumps({"id": url.split("/api/models/")[1].split("?")[0], "gated": gated, "cardData": {"license": licence},
                               "siblings": [{"rfilename": name, "size": size} for name, size in files.items()]}).encode()
        if url.endswith("/raw/main/model_index.json"):
            return json.dumps(index).encode()
        raise S.Problem(4, "Hugging Face does not have that (404).")

    monkeypatch.setattr(S, "hub_get", hub_get)
    return asked


# ---------------------------------------------------------------------------------------------------------------- a new model
def test_a_model_this_diffusers_can_run_is_described_and_its_manifest_drafted_from_the_real_call(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, FancyPipeline=pipeline_class("FancyPipeline", fancy_call))
    assert S.main(["Someone/Fancy-Image", "--out", str(tmp_path)]) == 0
    said = capsys.readouterr().out
    assert "licence apache-2.0" in said and "not gated" in said and "12.5 GB" in said
    assert "FancyPipeline" in said and "diffusers 9.9.9 here has FancyPipeline: yes" in said
    assert "guidance guidance_scale, negative prompt yes, progress callback yes" in said
    assert "use_enhancer=True" in said and "flavour='plain'" in said  # the options a manifest's "call" could fix, found from the signature
    draft = json.loads(said[said.index("{"):said.index("(nothing written")])
    IM.parse_manifest(draft, source="yours", file="draft.json")  # the draft is one the studio itself accepts
    assert (draft["id"], draft["name"], draft["repo"], draft["pipeline"], draft["gated"], draft["size_gb"]) == ("fancy-image", "Fancy Image", "Someone/Fancy-Image", "FancyPipeline", False, 12.5)
    assert draft["guidance"] == {"param": "guidance_scale", "min": 0, "max": 20, "default": 3.5} and draft["negative_prompt"] is True  # the pipeline's own default guidance
    assert "FIRST DRAFT" in draft["notes"] and "licence apache-2.0" in draft["licence"]
    assert not list(tmp_path.iterdir())  # nothing is written unless asked


def test_a_pipeline_without_guidance_or_a_negative_prompt_drafts_a_manifest_without_them(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)

    def plain_call(self, prompt=None, height=None, width=None, num_inference_steps=4, generator=None): ...

    fake_diffusers(monkeypatch, FancyPipeline=pipeline_class("FancyPipeline", plain_call))
    assert S.main(["Someone/Fancy-Image", "--out", str(tmp_path)]) == 0
    draft = json.loads(capsys.readouterr().out.split("the draft manifest:\n")[1].split("\n\n(nothing")[0])
    assert "guidance" not in draft and draft["negative_prompt"] is False


def test_write_saves_the_manifest_where_the_studio_looks_and_the_studio_reads_it(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, FancyPipeline=pipeline_class("FancyPipeline", fancy_call))
    assert S.main(["Someone/Fancy-Image", "--write", "--out", str(tmp_path), "--id", "fancy", "--name", "Fancy One"]) == 0
    assert "Look again" in capsys.readouterr().out
    registry = IM.load(tmp_path)
    assert registry.problems == () and registry.info("fancy").name == "Fancy One" and registry.info("fancy").source == "yours"


def test_write_never_replaces_a_file_that_is_there_without_force(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, FancyPipeline=pipeline_class("FancyPipeline", fancy_call))
    (tmp_path / "fancy-image.json").write_text("my own edits")
    assert S.main(["Someone/Fancy-Image", "--write", "--out", str(tmp_path)]) == 2
    assert "already there" in capsys.readouterr().err and (tmp_path / "fancy-image.json").read_text() == "my own edits"
    assert S.main(["Someone/Fancy-Image", "--write", "--force", "--out", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "fancy-image.json").read_text())["repo"] == "Someone/Fancy-Image"


def test_a_gated_model_says_so_and_a_licence_it_does_not_know_says_unknown(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch, gated=True, licence="other")
    fake_diffusers(monkeypatch, FancyPipeline=pipeline_class("FancyPipeline", fancy_call))
    assert S.main(["Someone/Fancy-Image", "--out", str(tmp_path)]) == 0
    said = capsys.readouterr().out
    assert "GATED (needs HF_TOKEN and accepted terms)" in said and "licence other" in said
    assert '"gated": true' in said


def test_a_repository_that_is_not_in_diffusers_format_is_refused_before_a_download_with_the_reason(S, monkeypatch, capsys, tmp_path):
    """The Stable Audio 3.0 lesson: no model_index.json, so diffusers answers a bare 404. Said here, once, in words."""
    hub_world(S, monkeypatch, files={"model.safetensors": 9_000_000_000, "config.json": 100})
    fake_diffusers(monkeypatch)
    assert S.main(["Someone/Not-Diffusers", "--out", str(tmp_path)]) == 3
    err = capsys.readouterr().err
    assert "no model_index.json" in err and "not in diffusers' format" in err and "404" in err and "converter" in err


def test_a_class_this_diffusers_does_not_have_says_which_and_what_to_do(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch)  # (no FancyPipeline)
    assert S.main(["Someone/Fancy-Image", "--out", str(tmp_path)]) == 3
    err = capsys.readouterr().err
    assert "diffusers 9.9.9 does not have FancyPipeline" in err and "STUDIO_IMAGE_LIBS" in err and '"libs"' in err and "--libs" in err


def test_a_placeholder_class_is_not_believed(S, monkeypatch, capsys, tmp_path):
    """When torch or transformers fail to import, diffusers hands out a placeholder that only errors on use: it must not pass for the class."""
    hub_world(S, monkeypatch)
    dummy = type("DummyObject", (), {})
    fake_diffusers(monkeypatch, FancyPipeline=dummy())
    assert S.main(["Someone/Fancy-Image", "--out", str(tmp_path)]) == 3
    assert "placeholder" in capsys.readouterr().err


def test_a_pipeline_whose_call_has_no_prompt_or_size_needs_an_adapter_of_its_own(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)

    def odd_call(self, image=None, strength=0.5): ...

    fake_diffusers(monkeypatch, FancyPipeline=pipeline_class("FancyPipeline", odd_call))
    assert S.main(["Someone/Fancy-Image", "--out", str(tmp_path)]) == 3
    assert "needs an adapter of its own" in capsys.readouterr().err


def test_a_model_index_without_a_class_is_refused(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch, index={"_diffusers_version": "0.43.0"})
    fake_diffusers(monkeypatch)
    assert S.main(["Someone/Fancy-Image", "--out", str(tmp_path)]) == 3
    assert "does not name a pipeline class" in capsys.readouterr().err


def test_a_libs_folder_is_put_first_on_the_path_and_named_in_the_manifest(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, FancyPipeline=pipeline_class("FancyPipeline", fancy_call))
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert S.main(["Someone/Fancy-Image", "--libs", str(tmp_path / "diffusers-0.43"), "--out", str(tmp_path)]) == 0
    assert sys.path[0] == str(tmp_path / "diffusers-0.43")
    assert '"libs": "diffusers-0.43"' in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------------------- Hugging Face says no
class Http(Exception):
    """Stands in for urllib's HTTPError in `hub_get`'s own handling, below."""


@pytest.mark.parametrize("code, words", [(403, "HF_TOKEN"), (401, "private or gated"), (404, "owner/name"), (500, "answered 500")])
def test_what_hugging_face_answers_is_said_in_words_that_say_what_to_do(S, monkeypatch, code, words):
    import urllib.error

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "reason", {}, None)

    monkeypatch.setattr(S.urllib.request, "urlopen", refuse)
    with pytest.raises(S.Problem) as caught:
        S.hub_get("https://huggingface.co/api/models/a/b", None)
    assert caught.value.code == 4 and words in caught.value.message


def test_an_unreachable_hugging_face_says_to_check_the_connection(S, monkeypatch):
    import urllib.error

    def unreachable(request, timeout):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(S.urllib.request, "urlopen", unreachable)
    with pytest.raises(S.Problem) as caught:
        S.hub_get("https://huggingface.co/api/models/a/b", None)
    assert caught.value.code == 4 and "could not be reached" in caught.value.message and "internet connection" in caught.value.message


def test_the_token_is_sent_when_there_is_one_and_not_otherwise(S, monkeypatch):
    seen: list[dict] = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"{}"

    def opened(request, timeout):
        seen.append(dict(request.header_items()))
        return Reply()

    monkeypatch.setattr(S.urllib.request, "urlopen", opened)
    S.hub_get("https://huggingface.co/x", "hf_secret")
    S.hub_get("https://huggingface.co/x", None)
    assert seen[0]["Authorization"] == "Bearer hf_secret" and "Authorization" not in seen[1]


def test_a_failure_of_the_hub_ends_the_check_with_its_words_and_code_4(S, monkeypatch, capsys):
    hub_world(S, monkeypatch, fail=S.Problem(4, "Hugging Face does not have that (404)."))
    assert S.main(["Someone/Missing"]) == 4
    assert "404" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["nonsense", "a/b/c", "/x", "x/", "a b/c", "../../etc/passwd"])
def test_a_repository_name_that_is_not_owner_slash_name_is_refused_before_any_request(S, monkeypatch, capsys, name):
    asked = hub_world(S, monkeypatch)
    assert S.main([name]) == 2
    assert "owner/name" in capsys.readouterr().err and asked == []


def test_a_repository_and_installed_together_or_neither_is_a_mistake(S, capsys):
    for argv in (["a/b", "--installed"], []):
        with pytest.raises(SystemExit) as caught:
            S.main(argv)
        assert caught.value.code == 2


@pytest.mark.parametrize("repo, expected", [("Tongyi-MAI/Z-Image", "z-image"), ("Baidu/ERNIE-Image-Turbo", "ernie-image-turbo"), ("Org/Model_v2.1", "model-v2.1"), ("o/__", "new-model")])
def test_the_id_is_made_from_the_repository_name(S, repo, expected):
    assert S.model_id_from(repo) == expected


# ---------------------------------------------------------------------------------------------------------------- the models you have
def shipped_classes(**changes):
    classes = {"ZImagePipeline": pipeline_class("ZImagePipeline", z_call), "ErnieImagePipeline": pipeline_class("ErnieImagePipeline", ernie_call)}
    classes.update(changes)
    return classes


def test_installed_says_ok_for_every_model_that_fits_and_asks_the_hub_if_it_still_answers(S, monkeypatch, capsys, tmp_path):
    asked = hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, **shipped_classes())
    assert S.main(["--installed", "--out", str(tmp_path)]) == 0
    said = capsys.readouterr().out
    assert said.count("ok       ") == 2 and "Z-Image (z-image)" in said and "ERNIE-Image (ernie-image)" in said and "every installed model passes" in said
    assert "its repository answers" in said and any("Tongyi-MAI/Z-Image/raw/main/model_index.json" in url for url in asked)


def test_installed_without_the_network_asks_nobody(S, monkeypatch, capsys, tmp_path):
    asked = hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, **shipped_classes())
    assert S.main(["--installed", "--no-network", "--out", str(tmp_path)]) == 0
    assert asked == [] and "not looked at (--no-network)" in capsys.readouterr().out


def test_installed_finds_the_model_a_new_diffusers_broke_by_name(S, monkeypatch, capsys, tmp_path):
    """A diffusers that dropped `use_pe` from ERNIE-Image's call, or lost Z-Image's class altogether: each is found, and the other model is still ok."""
    hub_world(S, monkeypatch)

    def newer_ernie(self, prompt=None, negative_prompt="", height=1024, width=1024, num_inference_steps=50, guidance_scale=4.0, generator=None, callback_on_step_end=None): ...

    fake_diffusers(monkeypatch, ErnieImagePipeline=pipeline_class("ErnieImagePipeline", newer_ernie))  # (no ZImagePipeline either)
    assert S.main(["--installed", "--no-network", "--out", str(tmp_path)]) == 5
    said = capsys.readouterr().out
    assert "PROBLEM  Z-Image (z-image): diffusers 9.9.9 does not have ZImagePipeline" in said
    assert "PROBLEM  ERNIE-Image (ernie-image): ErnieImagePipeline in this diffusers does not take 'use_pe'" in said and "2 problem(s)" in said


def test_installed_tells_of_a_manifest_of_the_persons_that_has_a_typo(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, **shipped_classes())
    (tmp_path / "typo.json").write_text(json.dumps({"id": "typo", "name": "Typo"}))
    assert S.main(["--installed", "--no-network", "--out", str(tmp_path)]) == 5
    assert 'PROBLEM  yours/typo.json: "repo" is missing' in capsys.readouterr().out


def test_installed_tells_when_a_models_repository_no_longer_answers(S, monkeypatch, capsys, tmp_path):
    def hub_get(url, token):
        if "Z-Image" in url:
            raise S.Problem(4, "Hugging Face does not have that (404). Check the name.")  # (what `hub_get` says of a 404: `read_json_file` turns it into "not there")
        return b"{}"

    monkeypatch.setattr(S, "hub_get", hub_get)
    fake_diffusers(monkeypatch, **shipped_classes())
    assert S.main(["--installed", "--out", str(tmp_path)]) == 5
    said = capsys.readouterr().out
    assert "PROBLEM  Z-Image (z-image): Tongyi-MAI/Z-Image has no model_index.json any more" in said and "z-image.json" in said and "ok       ERNIE-Image" in said


def test_installed_looks_for_a_models_own_diffusers_in_the_libs_folder_it_names(S, monkeypatch, capsys, tmp_path):
    hub_world(S, monkeypatch)
    fake_diffusers(monkeypatch, **shipped_classes())
    (tmp_path / "newer.json").write_text(json.dumps({
        "id": "newer", "name": "Newer", "repo": "o/newer", "pipeline": "ZImagePipeline", "licence": "ok", "libs": "diffusers-0.43", "negative_prompt": True,
        "sizes": {"multiple": 16, "min": 512, "max": 1024, "max_megapixels": 1.1, "aspect_ratios": {"1:1": [1024, 1024]}}, "steps": {"min": 4, "max": 50, "default": 20},
        "guidance": {"param": "guidance_scale", "min": 1, "max": 9, "default": 4}, "call": {"cfg_normalization": False}}))
    monkeypatch.setenv("STUDIO_IMAGE_LIBS", str(tmp_path / "libs"))
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert S.main(["--installed", "--no-network", "--out", str(tmp_path)]) == 0
    assert str(tmp_path / "libs" / "diffusers-0.43") in sys.path
