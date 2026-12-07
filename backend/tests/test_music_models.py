"""Three music models behind one Music tab (DESIGN.md §51, criteria 576 to 592), with the fake pipeline and, for the two new real ones, a stand-in for `diffusers`.

MiniMax-Music3 was heard to sound mediocre, to sing when asked not to, and to make tracks shorter than the length set (its language model decides when the piece is over). 1.31 adds Stable
Audio 3.0 (instrumental only, exactly the length asked) and ACE-Step 1.5 (exactly the length asked, up to ten minutes) beside it. What these protect, in a person's terms:
  - **each request is judged by the model it is for**: a model that cannot sing refuses lyrics in words that name the models that can; each has its own longest track and its own steps;
  - **a run says which model made it** (its options, its model id), and the model asked for is the one that runs: switching stops the other model first, never two in memory;
  - **a model that cannot run here says why and the others still work**; a run for it is refused at the field with nothing queued;
  - **the new real pipelines make the call the cards describe**: the length as a duration, the steps, the lyrics ACE-Step is given for "no singing", progress per step, Cancel through the
    callback, the sound as 16-bit stereo at the model's own rate, and a gated model's refusal told in words that say what to do.
"""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import create_run, wait_for
from test_music_runs import audio_bytes, create_music, run_and_wait

from studio import musicmodels as M
from studio.config import ConfigError, Settings
from studio.pipelines import real_music_diffusers as RD
from studio.pipelines.base import Canceled, MusicJob, PipelineLoadError
from studio.worker_client import WorkerClient, worker_env

MINIMAX, STABLE, ACE = M.MINIMAX, M.STABLE_AUDIO, M.ACE_STEP


def worker(client) -> dict:
    return client.get("/api/status").json()["worker"]


def models(client) -> dict:
    return {item["id"]: item for item in client.get("/api/capabilities").json()["music"]["models"]}


def settled(client, timeout: float = 15.0) -> dict:
    """The models' own words once every start-up check has finished (they run in the background after the server starts)."""
    deadline = time.monotonic() + timeout
    while True:
        found = models(client)
        if all(item["state"] not in ("pending", "running") for item in found.values()):
            return found
        assert time.monotonic() < deadline, found
        time.sleep(0.05)


# ------------------------------------------------------------------ the registry
def test_the_registry_says_what_each_model_can_do():
    assert M.ids() == (MINIMAX, STABLE, ACE) and M.DEFAULT_ID == MINIMAX
    assert (M.info(MINIMAX).lyrics, M.info(MINIMAX).exact_length) == (True, False), "MiniMax sings, and the length it is asked for is only an upper bound"
    assert (M.info(STABLE).lyrics, M.info(STABLE).exact_length, M.info(STABLE).gated) == (False, True, True), "Stable Audio is instrumental, exact in length, and gated"
    assert (M.info(ACE).lyrics, M.info(ACE).exact_length, M.info(ACE).max_seconds) == (True, True, 600), "ACE-Step sings, is exact, and goes to ten minutes"
    assert M.info("").id == MINIMAX and M.info(None).id == MINIMAX, "no name is the default model"
    assert M.max_seconds_for(M.info(ACE), 300) == 300 and M.max_seconds_for(M.info(MINIMAX), 600) == 360, "the person's limit lowers a model's own; it never raises it"
    with pytest.raises(M.UnknownMusicModel, match="use one of: minimax-music3, stable-audio-3, ace-step"):
        M.info("suno")


# ------------------------------------------------------------------ the settings
def test_the_settings_name_each_models_repository_and_the_default():
    s = Settings.from_env({})
    assert (s.music_default, s.music_repo_for(""), s.music_repo_for(STABLE), s.music_repo_for(ACE)) == (
        MINIMAX, "MiniMaxAI/MiniMax-Music3", "/models/stable-audio-3-diffusers", "ACE-Step/acestep-v15-xl-turbo-diffusers")  # (Stable Audio: the folder the converter writes; Stability's own repo has no model_index.json and cannot be loaded by name)
    assert s.music_repo_for(STABLE) == M.CONVERTED_STABLE_AUDIO == M.info(STABLE).default_repo
    s = Settings.from_env({"STUDIO_MUSIC_DEFAULT": "Stable-Audio-3", "STUDIO_MUSIC_MODEL_STABLE_AUDIO": "/models/sa3", "STUDIO_MUSIC_MODEL_ACE_STEP": "ACE-Step/acestep-v15-xl-sft-diffusers",
                           "STUDIO_MUSIC_MODEL": "/models/minimax", "STUDIO_MUSIC_ACE_INSTRUMENTAL": "empty"})
    assert (s.music_default, s.music_repo_for(""), s.music_repo_for(MINIMAX), s.music_repo_for(ACE), s.music_ace_instrumental) == (
        STABLE, "/models/sa3", "/models/minimax", "ACE-Step/acestep-v15-xl-sft-diffusers", "empty")
    with pytest.raises(ConfigError) as info:
        Settings.from_env({"STUDIO_MUSIC_DEFAULT": "suno", "STUDIO_MUSIC_ACE_INSTRUMENTAL": "sometimes"})
    assert "STUDIO_MUSIC_DEFAULT" in str(info.value) and "STUDIO_MUSIC_ACE_INSTRUMENTAL" in str(info.value)


def test_each_worker_is_started_with_its_own_model_and_engine():
    settings = Settings.from_env({"STUDIO_PIPELINE": "fake", "STUDIO_MUSIC_MODEL_STABLE_AUDIO": "/models/sa3"})
    commands = {engine: WorkerClient(settings, lambda event: None, "music", engine).command() for engine in ("", STABLE, ACE)}
    for engine, wanted_engine, wanted_model in (("", MINIMAX, "MiniMaxAI/MiniMax-Music3"), (STABLE, STABLE, "/models/sa3"), (ACE, ACE, "ACE-Step/acestep-v15-xl-turbo-diffusers")):
        command = commands[engine]
        assert command[command.index("--engine") + 1] == wanted_engine and command[command.index("--model") + 1] == wanted_model
    assert worker_env(Settings.from_env({"STUDIO_MUSIC_ACE_INSTRUMENTAL": "empty"}), "music")["STUDIO_MUSIC_ACE_INSTRUMENTAL"] == "empty"
    assert "STUDIO_MUSIC_ACE_INSTRUMENTAL" not in {key for key in worker_env(Settings.from_env({}), "image") if key not in os.environ}, "only the music worker is told"


# ------------------------------------------------------------------ the request is judged by its model
def test_a_run_says_which_model_made_it_and_defaults_to_the_settings_choice(client_factory):
    client = client_factory(music_default=STABLE)
    run = run_and_wait(client)  # (no music_model sent)
    assert run["status"] == "done" and run["options"]["music_model"] == STABLE and run["model_id"] == "fake-stable-audio-3"
    chosen = run_and_wait(client, music_model=ACE)
    assert chosen["options"]["music_model"] == ACE and chosen["model_id"] == "fake-ace-step"
    assert run_and_wait(client, music_model=MINIMAX)["model_id"] == "fake-music"


def test_a_model_that_cannot_sing_refuses_lyrics_in_words_that_name_the_models_that_can(client):
    response = client.post("/api/runs", json={"mode": "music", "prompt": "a slow piano", "lyrics": "[Verse]\nla la", "options": {"music_model": STABLE}})
    assert response.status_code == 422, response.text
    message = response.json()["detail"][0]["msg"]
    assert "Stable Audio 3.0 makes instrumental music only" in message and "MiniMax-Music3, ACE-Step 1.5" in message and response.json()["detail"][0]["loc"][-1] == "lyrics"
    assert create_music(client, lyrics="[Verse]\nla la", music_model=ACE)["id"], "a model that sings takes them"
    assert create_music(client, lyrics="   ", music_model=STABLE)["id"], "blank lyrics are no lyrics: instrumental"


@pytest.mark.parametrize("model, duration, ok", [
    (MINIMAX, 300, True), (MINIMAX, 301, False),  # (the person's setting is 300 by default; MiniMax's own limit is 360)
    (STABLE, 300, True), (STABLE, 301, False),
    (ACE, 300, True), (ACE, 301, False),
])
def test_the_longest_track_is_the_models_or_the_persons_whichever_is_less(client, model, duration, ok):
    response = client.post("/api/runs", json={"mode": "music", "prompt": "a slow piano", "options": {"music_model": model, "duration": duration}})
    assert response.status_code == (201 if ok else 422), response.text
    if not ok:
        assert f"for {M.info(model).name}" in response.json()["detail"][0]["msg"]


def test_each_model_goes_as_long_as_it_can_when_the_person_allows_it(client_factory):
    client = client_factory(music_max_seconds=600)
    for model, longest in ((MINIMAX, 360), (STABLE, 380), (ACE, 600)):
        ok = client.post("/api/runs", json={"mode": "music", "prompt": "x", "options": {"music_model": model, "duration": longest}})
        over = client.post("/api/runs", json={"mode": "music", "prompt": "x", "options": {"music_model": model, "duration": longest + 1}})
        assert (ok.status_code, over.status_code) == (201, 422), (model, ok.text, over.text)
    assert models(client)[ACE]["duration"] == {"min": 10, "max": 600, "default": 60}


@pytest.mark.parametrize("model, steps, ok", [(MINIMAX, 9, False), (MINIMAX, 10, True), (STABLE, 3, False), (STABLE, 4, True), (STABLE, 32, True), (STABLE, 33, False), (ACE, 60, True), (ACE, 61, False)])
def test_each_model_has_its_own_steps(client, model, steps, ok):
    response = client.post("/api/runs", json={"mode": "music", "prompt": "x", "options": {"music_model": model, "steps": steps, "duration": 30}})
    assert response.status_code == (201 if ok else 422), response.text


def test_the_usual_steps_are_each_models_own(client):
    for model, usual in ((MINIMAX, 30), (STABLE, 8), (ACE, 8)):
        assert run_and_wait(client, music_model=model)["options"]["steps"] == usual


def test_an_unknown_model_is_refused_at_its_field_with_the_names_there_are(client):
    response = client.post("/api/runs", json={"mode": "music", "prompt": "x", "options": {"music_model": "suno"}})
    assert response.status_code == 422 and "use one of: minimax-music3, stable-audio-3, ace-step" in response.text
    assert response.json()["detail"][0]["loc"][-1] == "music_model"


def test_the_model_is_only_for_music(client):
    response = client.post("/api/runs", json={"mode": "generate", "prompt": "x", "options": {"music_model": ACE}})
    assert response.status_code == 422 and "Only used for music" in response.text


# ------------------------------------------------------------------ the run goes to the model it names
def test_each_model_makes_its_own_track_from_the_same_words(client):
    tracks = {}
    for model in (MINIMAX, STABLE, ACE):
        run = run_and_wait(client, music_model=model, seed=11)
        assert run["status"] == "done" and run["options"]["music_model"] == model
        tracks[model] = audio_bytes(client, run["tracks"][0])
    assert len({bytes(data) for data in tracks.values()}) == 3, "the same description, length and seed make a different track on each model"


def test_a_model_that_cannot_sing_never_plays_a_second_voice_and_one_that_can_does(client):
    sung = audio_bytes(client, run_and_wait(client, lyrics="[Verse]\nla la", music_model=ACE, seed=3)["tracks"][0])
    plain = audio_bytes(client, run_and_wait(client, music_model=ACE, seed=3)["tracks"][0])
    assert sung != plain, "ACE-Step with lyrics is a different track from its instrumental"


def test_switching_models_stops_the_other_first_and_the_same_model_reuses_its_worker(client):
    first = run_and_wait(client, music_model=MINIMAX)
    pid = worker(client)["pid"]
    assert worker(client)["model"] == "music" and worker(client)["engine"] == MINIMAX
    assert run_and_wait(client, music_model=MINIMAX)["status"] == "done" and worker(client)["pid"] == pid, "the same model twice reuses its worker"
    assert run_and_wait(client, music_model=STABLE)["status"] == "done"
    assert worker(client)["engine"] == STABLE and worker(client)["pid"] != pid
    live = [key for key, c in client.app.state.jobs._clients.items() if c.alive()]
    assert live == [f"music:{STABLE}:"], "never two models in memory"
    assert run_and_wait(client, music_model=ACE)["status"] == "done" and worker(client)["engine"] == ACE
    assert first["status"] == "done"


def test_an_old_run_without_a_model_in_its_options_is_retried_on_minimax(client_factory):
    # The server's default is ACE-Step here ON PURPOSE. With MiniMax as the default (the usual setting) "the model that made an old run" and "the default" are the same model, and a rule
    # that wrongly said "the default" would pass: a person who then changed the default would have their old tracks retried on a model that did not make them.
    client = client_factory(music_default=ACE)
    run = run_and_wait(client)
    row = client.app.state.db.get_run(run["id"])
    options = json.loads(row["options_json"])
    options.pop("music_model")  # a run from before 1.31
    with client.app.state.db.tx() as c:
        c.execute("UPDATE runs SET options_json=? WHERE id=?", (json.dumps(options), run["id"]))
    assert client.app.state.jobs._kind_of(client.app.state.db.get_run(run["id"])) == f"music:{MINIMAX}:"


def _fake_track(model_id: str, seed: int = 7) -> tuple[list[str], object]:
    """The stand-in pipeline for one model, run once on a fixed job: the stages it reported, in order, and its result."""
    from studio.pipelines.fake_music import FakeMusicPipeline

    job = MusicJob(run_id="r", mode="music", prompt="slow ambient pads", lyrics="[Instrumental]", duration=30, steps=8, seeds=[seed], model_id=model_id)
    stages: list[str] = []
    result = FakeMusicPipeline(step_delay_ms=0, engine=model_id).generate(job, 0, seed, lambda stage, step, total: stages.append(stage))
    return stages, result


def test_only_minimax_has_a_composing_stage_in_the_stand_in_too(client):
    # The page shows two bars (composing, then rendering) for a model that composes and one for a diffusion model. The stand-in is what the browser tests and every server test see, so it
    # has to report the stages the way each real model does, or those tests would pass while the real cards showed a bar that never moves.
    minimax, _ = _fake_track(MINIMAX)
    assert minimax[0] == "compose" and "compose" in minimax and minimax.index("render") > minimax.index("compose") and minimax[-1] == "finish"
    for model in (STABLE, ACE):
        stages, _ = _fake_track(model)
        assert "compose" not in stages, f"{model} is a diffusion model: it has only rendering steps"
        assert stages[0] == "render" and stages[-1] == "finish"


def test_the_stand_in_makes_a_different_tune_for_each_model_so_a_track_shows_which_made_it(client):
    # "Try on every model" sends one description and one seed to all three; if the stand-in made the same sound for each, a test could not tell the models' tracks apart (or notice a
    # track that went to the wrong model).
    tunes = {model: _fake_track(model)[1].pcm for model in (MINIMAX, STABLE, ACE)}
    assert len(set(tunes.values())) == 3
    assert _fake_track(STABLE)[1].pcm == tunes[STABLE], "and the same model, description and seed always make the same tune"


def test_loading_a_music_model_names_it_and_unloading_unloads_it(client):
    response = client.post("/api/model/load", json={"model": "music", "engine": ACE})
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 10
    while worker(client)["state"] != "ready":
        assert time.monotonic() < deadline, worker(client)
        time.sleep(0.02)
    assert worker(client)["model"] == "music" and worker(client)["engine"] == ACE
    assert client.post("/api/model/load", json={"model": "music", "engine": "suno"}).status_code == 422
    assert client.post("/api/model/unload", json={"model": "music"}).status_code == 200


# ------------------------------------------------------------------ what the page is told
def test_the_capabilities_tell_the_page_each_models_abilities_and_limits(client):
    by_id = settled(client)
    assert list(by_id) == [MINIMAX, STABLE, ACE]
    stable = by_id[STABLE]
    assert (stable["name"], stable["lyrics"], stable["exact_length"], stable["gated"], stable["description"]) == ("Stable Audio 3.0", False, True, True, "plain")
    assert [by_id[model]["compose"] for model in (MINIMAX, STABLE, ACE)] == [True, False, False], "only MiniMax-Music3 has a composing stage before its rendering"
    assert stable["duration"] == {"min": 10, "max": 300, "default": 60} and stable["steps"] == {"min": 4, "max": 32, "default": 8}
    assert stable["url"].startswith("https://huggingface.co/") and "HF_TOKEN" in stable["licence"] and stable["model"] == "fake-stable-audio-3"
    assert by_id[MINIMAX]["description"] == "structured" and by_id[MINIMAX]["lyrics"] is True and by_id[MINIMAX]["exact_length"] is False
    assert all(item["available"] and item["state"] == "done" and item["reason"] is None for item in by_id.values())
    caps = client.get("/api/capabilities").json()
    assert caps["music"]["default"] == MINIMAX and caps["limits"]["music"]["steps"] == {"min": 10, "max": 60, "default": 30}, "the old fields are the default model's"


def test_the_default_models_limits_are_the_old_fields(client_factory):
    client = client_factory(music_default=ACE)
    limits = client.get("/api/capabilities").json()["limits"]["music"]
    assert limits["steps"] == {"min": 4, "max": 60, "default": 8} and limits["duration"] == {"min": 10, "max": 300, "default": 60}


def test_a_model_that_cannot_run_here_says_why_and_the_others_still_work(client_factory, monkeypatch):
    monkeypatch.setenv("STUDIO_FAKE_MUSIC_UNAVAILABLE", STABLE)
    client = client_factory()
    by_id = settled(client)
    assert by_id[STABLE]["available"] is False and "Stable Audio 3.0 pipeline is not installed" in by_id[STABLE]["reason"] and "Rebuild" in by_id[STABLE]["hint"]
    assert by_id[MINIMAX]["available"] and by_id[ACE]["available"]
    caps = client.get("/api/capabilities").json()
    assert "music" in caps["modes"] and caps["music"]["available"] is True, "the tab works while any model does"
    refused = client.post("/api/runs", json={"mode": "music", "prompt": "x", "options": {"music_model": STABLE}})
    assert refused.status_code == 422 and "Stable Audio 3.0 can't run here" in refused.text and refused.json()["detail"][0]["loc"][-1] == "music_model"
    assert client.get("/api/runs").json()["runs"] == [], "nothing was queued"
    assert client.post("/api/model/load", json={"model": "music", "engine": STABLE}).status_code == 409
    assert run_and_wait(client, music_model=ACE)["status"] == "done"


def test_when_no_model_can_run_the_tab_is_off_with_the_defaults_words(client_factory, monkeypatch):
    monkeypatch.setenv("STUDIO_FAKE_MUSIC_UNAVAILABLE", ",".join(M.ids()))
    client = client_factory()
    settled(client)
    caps = client.get("/api/capabilities").json()
    assert caps["music"]["available"] is False and "music" not in caps["modes"] and "MiniMax-Music3 pipeline is not installed" in caps["music"]["reason"]


# ------------------------------------------------------------------ the two new real pipelines, against a stand-in for diffusers
RATE = 8000


class FakeGenerator:
    def __init__(self, device):
        self.device, self.seed = device, None

    def manual_seed(self, seed):
        self.seed = seed
        return self


class FakeTorch:
    float32 = "float32"
    float16 = "float16"
    bfloat16 = "bfloat16"
    Generator = FakeGenerator


class FakeDiffusersPipeline:
    """Records its call; calls the step callback as diffusers does (the pipeline, the step, the timestep, the tensors) and returns what `output_type="np"` returns."""

    instances: list = []

    def __init__(self):
        self.calls = []
        self.sample_rate = RATE  # ACE-Step's
        self.vae = SimpleNamespace(config=SimpleNamespace(sampling_rate=RATE))  # Stable Audio's
        self.device = None
        FakeDiffusersPipeline.instances.append(self)

    @classmethod
    def from_pretrained(cls, model, **kwargs):
        pipe = cls()
        pipe.loaded = (model, kwargs)
        return pipe

    def to(self, device):
        self.device = device
        return self

    def set_progress_bar_config(self, **kwargs):
        pass

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        seconds = kwargs.get("duration") or kwargs.get("audio_duration")
        for step in range(kwargs["num_inference_steps"]):
            assert kwargs["callback_on_step_end"](self, step, 0.5, {"latents": None}) == {}, "the callback returns a dict, as diffusers requires"
        return SimpleNamespace(audios=np.full((1, 2, int(seconds * RATE)), 0.25, dtype=np.float32))


@pytest.fixture
def stand_in(monkeypatch):
    FakeDiffusersPipeline.instances.clear()
    monkeypatch.setattr(RD, "import_runtime", lambda class_name, label: (FakeTorch, FakeDiffusersPipeline))
    monkeypatch.setattr(RD, "device_info", lambda torch: {"name": "stand-in"})


def job(**over):
    base = dict(run_id="a" * 32, mode="music", prompt="Ambient piano, 90 BPM", lyrics="[Instrumental]", duration=12, steps=8, seeds=[7], model_id="x")
    base.update(over)
    return MusicJob(**base)


def made(pipeline, **over):
    events = []
    pipeline.load()
    result = pipeline.generate(job(**over), 0, 7, lambda stage, step, total: events.append((stage, step, total)))
    return result, events, FakeDiffusersPipeline.instances[-1]


def test_stable_audio_is_asked_for_the_length_and_the_steps_and_nothing_about_lyrics(stand_in):
    pipeline = RD.RealStableAudioMusic("stabilityai/stable-audio-3-medium", hub_mode="offline", device="cpu", dtype="float32")
    result, events, pipe = made(pipeline, duration=12, steps=8, lyrics="[Verse]\nla la")
    [(args, kwargs)] = pipe.calls
    assert args == ("Ambient piano, 90 BPM",) and kwargs["duration"] == 12.0 and kwargs["num_inference_steps"] == 8 and kwargs["output_type"] == "np"
    assert "lyrics" not in kwargs and kwargs["generator"].seed == 7 and kwargs["generator"].device == "cpu"
    assert pipe.loaded == ("stabilityai/stable-audio-3-medium", {"torch_dtype": "float32", "local_files_only": True}), "offline mode loads from the cache only"
    assert (result.sample_rate, result.channels, result.seconds) == (RATE, 2, 12.0), "the length asked for is the length made"
    assert len(result.pcm) == 12 * RATE * 2 * 2, "16-bit stereo"
    assert events == [("render", step, 8) for step in range(1, 9)] + [("finish", 0, 1)], "progress per step, then the end; no composing stage for a diffusion model"


def test_ace_step_gets_the_lyrics_or_the_tag_and_the_length_in_seconds(stand_in, monkeypatch):
    pipeline = RD.RealAceStepMusic("ACE-Step/acestep-v15-xl-turbo-diffusers", hub_mode="offline", device="cpu", dtype="float32")
    result, events, pipe = made(pipeline, duration=20, steps=4, lyrics="[Verse]\nla la")
    [(args, kwargs)] = pipe.calls
    assert args == () and kwargs["prompt"] == "Ambient piano, 90 BPM" and kwargs["lyrics"] == "[Verse]\nla la" and kwargs["audio_duration"] == 20.0 and kwargs["num_inference_steps"] == 4
    assert (result.sample_rate, result.seconds) == (RATE, 20.0) and len(events) == 5
    _, _, instrumental = made(pipeline, lyrics="[Instrumental]")
    assert instrumental.calls[-1][1]["lyrics"] == "[Instrumental]", "no singing is asked for with the tag, by default"
    monkeypatch.setenv("STUDIO_MUSIC_ACE_INSTRUMENTAL", "empty")
    _, _, other_way = made(pipeline, lyrics="[Instrumental]")
    assert other_way.calls[-1][1]["lyrics"] == "", "STUDIO_MUSIC_ACE_INSTRUMENTAL=empty asks the other way"
    _, _, sung = made(pipeline, lyrics="[Verse]\nla la")
    assert sung.calls[-1][1]["lyrics"] == "[Verse]\nla la", "lyrics that are words are never replaced"


def test_each_model_loads_in_the_precision_of_its_own_example(stand_in):
    """Stable Audio's card and pipeline example use float16; ACE-Step's use bfloat16. A different one is asked for by naming it."""
    for cls, expected in ((RD.RealStableAudioMusic, "float16"), (RD.RealAceStepMusic, "bfloat16")):
        pipeline = cls("some/repo", hub_mode="offline", device="cpu")
        pipeline.load()
        assert FakeDiffusersPipeline.instances[-1].loaded[1]["torch_dtype"] == expected
    assert RD.RealStableAudioMusic("some/repo", dtype="float32").dtype == "float32"


def test_cancel_raised_in_the_progress_callback_passes_through_the_pipeline(stand_in):
    pipeline = RD.RealStableAudioMusic("x", hub_mode="offline", device="cpu", dtype="float32")
    pipeline.load()

    def cancel_at_step_three(stage, step, total):
        if stage == "render" and step == 3:
            raise Canceled()

    with pytest.raises(Canceled):
        pipeline.generate(job(), 0, 7, cancel_at_step_three)


def test_a_model_that_is_not_loaded_says_so(stand_in):
    with pytest.raises(RD.PipelineError, match="not loaded"):
        RD.RealAceStepMusic("x", device="cpu").generate(job(), 0, 7, lambda *a: None)


@pytest.mark.parametrize("text", ["401 Client Error: Unauthorized for url", "403 Forbidden", "Cannot access gated repo for url", "access to model is restricted"])
def test_a_gated_models_refusal_says_what_to_do(text):
    pipeline = RD.RealStableAudioMusic("stabilityai/stable-audio-3-medium")
    error = pipeline.translate_load(OSError(text), FakeTorch)
    assert isinstance(error, PipelineLoadError) and "gated" in error.message
    assert "stabilityai/stable-audio-3-medium" in error.hint and "HF_TOKEN" in error.hint and "accept its terms" in error.hint


# ------------------------------------------------------------------ a model whose files are not in diffusers' format (Stable Audio 3.0: found by the first real try)
# `stabilityai/stable-audio-3-medium` holds Stability's own files (`model.safetensors`, `model_config.json`) and no `model_index.json`, so diffusers' `from_pretrained` on it answers
# "404 Entry Not Found". The studio loads a converted copy from a folder instead, and says in words when that copy is not there. These tests hold the words and the rule, not the conversion.
def test_a_folder_that_is_not_ready_is_told_in_words_without_the_network(tmp_path):
    reason, hint = M.layout_problem(M.info(STABLE), str(tmp_path / "nowhere"))
    assert "converted" in reason and "Stability AI" in reason and "convert_stable_audio_3.py" in hint and "docker compose exec studio" in hint
    (tmp_path / "half").mkdir()  # a folder that is there but has no model_index.json is the same story (an interrupted conversion, or a wrong folder)
    assert M.layout_problem(M.info(STABLE), str(tmp_path / "half")) == (reason, hint)
    (tmp_path / "half" / "model_index.json").write_text("{}")
    assert M.layout_problem(M.info(STABLE), str(tmp_path / "half")) is None, "model_index.json is what diffusers reads first: with it the folder is ready"


def test_a_hub_id_a_folder_of_another_model_and_minimax_are_not_judged_here(tmp_path):
    assert M.layout_problem(M.info(STABLE), "stabilityai/stable-audio-3-medium") is None, "a Hub id is judged when it loads (it takes a question to the Hub)"
    assert M.layout_problem(M.info(ACE), "ACE-Step/acestep-v15-xl-turbo-diffusers") is None
    assert M.layout_problem(M.info(MINIMAX), str(tmp_path / "nowhere")) is None, "MiniMax-Music3 does not load through diffusers' from_pretrained"
    (tmp_path / "ace").mkdir()
    reason, hint = M.layout_problem(M.info(ACE), str(tmp_path / "ace"))
    assert "not a diffusers model" in reason and "model_index.json" in reason and "convert" not in reason, "only the model that has a converter is told to convert"
    assert "does not exist" in M.layout_problem(M.info(ACE), str(tmp_path / "gone"))[0]
    assert M.is_folder("/models/x") and M.is_folder("./x") and M.is_folder("~/x") and not M.is_folder("org/name") and M.is_folder(str(tmp_path))


def test_the_chooser_and_the_queue_hold_back_a_model_whose_folder_is_not_ready_and_let_it_in_when_it_is(client, tmp_path):
    import dataclasses

    settled(client)  # (the start-up checks run in the background after the server starts: a model is not "available" until its own has passed)
    jobs = client.app.state.jobs
    folder = tmp_path / "sa3"
    # the server's tests run the fake pipeline, which has no folders and so is never judged; judge as the real one is
    jobs.settings = dataclasses.replace(jobs.settings, pipeline="real", music_model_stable_audio=str(folder))
    by_id = {item["id"]: item for item in jobs.music_models_status()}
    assert by_id[STABLE]["available"] is False and "converted" in by_id[STABLE]["reason"] and "convert_stable_audio_3.py" in by_id[STABLE]["hint"]
    assert by_id[MINIMAX]["available"] and by_id[ACE]["available"], "the others are not held back"
    reason, hint = jobs.music_model_check(STABLE)
    assert reason.startswith("Stable Audio 3.0 can't run here: ") and "convert_stable_audio_3.py" in hint
    assert jobs.music_model_check(MINIMAX) is None
    folder.mkdir()
    (folder / "model_index.json").write_text("{}")  # the conversion finished: no restart, the next look finds it
    assert {item["id"]: item for item in jobs.music_models_status()}[STABLE]["available"] is True and jobs.music_model_check(STABLE) is None


def test_the_fake_pipeline_has_no_folders_so_nothing_is_held_back_by_them(client):
    # Stable Audio's setting is the converted folder, which does not exist where the tests run; the fake pipeline must not be judged by it, or every other test would see the model off.
    assert client.app.state.jobs.settings.pipeline == "fake" and client.app.state.jobs.settings.music_repo_for(STABLE) == M.CONVERTED_STABLE_AUDIO
    assert all(item["available"] for item in settled(client).values())


class HubStandIn:
    """Stands in for `huggingface_hub` (not installed where the tests run): `file_exists` answers as told, and records what it was asked."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def file_exists(self, repo, filename, **kwargs):
        self.asked.append((repo, filename))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _loaded_from(pipeline) -> str:
    return FakeDiffusersPipeline.instances[-1].loaded[0]


def test_loading_a_folder_that_is_not_ready_says_what_to_do_and_loads_nothing(stand_in, tmp_path):
    pipeline = RD.RealStableAudioMusic(str(tmp_path / "sa3"), hub_mode="auto", device="cpu", dtype="float32")
    with pytest.raises(PipelineLoadError) as info:
        pipeline.load()
    assert "converted" in info.value.message and "convert_stable_audio_3.py" in info.value.hint and not FakeDiffusersPipeline.instances, "nothing was loaded"
    (tmp_path / "sa3").mkdir()
    (tmp_path / "sa3" / "model_index.json").write_text("{}")
    pipeline.load()
    assert _loaded_from(pipeline) == str(tmp_path / "sa3")


def test_loading_a_hub_repository_without_a_model_index_names_the_repository_and_the_setting_to_change(stand_in, monkeypatch):
    # what the first real try ran into: the repository answered, but has no model_index.json
    hub = HubStandIn(False)
    monkeypatch.setitem(__import__("sys").modules, "huggingface_hub", hub)
    pipeline = RD.RealStableAudioMusic("stabilityai/stable-audio-3-medium", hub_mode="auto", device="cpu", dtype="float32")
    with pytest.raises(PipelineLoadError) as info:
        pipeline.load()
    assert hub.asked == [("stabilityai/stable-audio-3-medium", "model_index.json")] and not FakeDiffusersPipeline.instances
    assert "stabilityai/stable-audio-3-medium" in info.value.message and "not in diffusers' format" in info.value.message and "converted" in info.value.message
    assert "STUDIO_MUSIC_MODEL_STABLE_AUDIO=/models/stable-audio-3-diffusers" in info.value.hint and "convert_stable_audio_3.py" in info.value.hint


@pytest.mark.parametrize("answer, expected", [(True, "loads"), (OSError("the Hub is unreachable"), "loads"), (False, "refuses")])
def test_the_hub_check_only_stops_a_repository_that_is_known_to_have_no_model_index(stand_in, monkeypatch, answer, expected):
    # a repository that has one loads; a check that cannot be made (no network, a gated repository this token cannot open) is not this check's to report: the load says what went wrong
    monkeypatch.setitem(__import__("sys").modules, "huggingface_hub", HubStandIn(answer))
    pipeline = RD.RealAceStepMusic("ACE-Step/acestep-v15-xl-turbo-diffusers", hub_mode="auto", device="cpu", dtype="float32")
    if expected == "refuses":
        with pytest.raises(PipelineLoadError, match="no model_index.json"):
            pipeline.load()
    else:
        pipeline.load()
        assert _loaded_from(pipeline) == "ACE-Step/acestep-v15-xl-turbo-diffusers"


def test_offline_mode_does_not_ask_the_hub(stand_in, monkeypatch):
    hub = HubStandIn(False)
    monkeypatch.setitem(__import__("sys").modules, "huggingface_hub", hub)
    RD.RealStableAudioMusic("stabilityai/stable-audio-3-medium", hub_mode="offline", device="cpu", dtype="float32").load()
    assert hub.asked == [], "offline mode never touches the network, and so never asks"


def test_the_exact_error_of_the_first_real_try_is_told_in_words():
    # the text a person saw, from diffusers through huggingface_hub: it must come out as the conversion words and not as a bare 404
    entry_not_found = type("RemoteEntryNotFoundError", (Exception,), {})
    exc = entry_not_found("404 Client Error. (Request ID: Root=1-6b15763e-64c951ce08e749775eec827c;3a38c399) Entry Not Found for url: "
                          "https://huggingface.co/stabilityai/stable-audio-3-medium/resolve/main/model_index.json.")
    error = RD.RealStableAudioMusic("stabilityai/stable-audio-3-medium").translate_load(exc, FakeTorch)
    assert isinstance(error, PipelineLoadError) and "converted" in error.message and "convert_stable_audio_3.py" in error.hint
    other = RD.RealAceStepMusic("ACE-Step/acestep-v15-xl-turbo-diffusers").translate_load(exc, FakeTorch)
    assert "not a diffusers model" in other.message and "convert" not in other.message, "a model that has no converter gets the plain words"
    assert "model_index" not in RD.RealStableAudioMusic("x").translate_load(OSError("some other trouble"), FakeTorch).message, "any other failure is not mistaken for this one"


# ------------------------------------------------------------------ long Stable Audio tracks: the rotary position tables stay in float32 (DESIGN.md 51.13)
# A five-minute track turned to digital noise after about three minutes. diffusers makes Stable Audio's rotary positions with `torch.arange(length, dtype=inv_freq.dtype)`, `inv_freq` is a buffer,
# and loading the model as float16 makes it float16: whole numbers are exact only up to 2048 and in steps of 2 above, so past that neighbouring frames get the same angle and the audio decoder
# cannot tell them apart. These tests hold the fix with stand-ins shaped like diffusers' classes (torch is not installed where the tests run).
import numpy as _np


class Table:
    """Stands in for a tensor of frequencies: a dtype, a device, values, `tolist()` and `.to(device=...)`, which keeps the dtype as torch's does."""

    def __init__(self, values, dtype, device="cuda"):
        self.values, self.dtype, self.device, self.shape = list(values), dtype, device, (len(values),)

    def tolist(self):
        return list(self.values)

    def to(self, device):
        return Table(self.values, self.dtype, device)


def _frequencies(dim, base=10000):
    return [1.0 / base ** (i / dim) for i in range(0, dim, 2)]


def make_rotary(name, module="diffusers.models.transformers.x", dim=64, base=10000, half=True):
    """A rotary class called `name` in `module`, built as diffusers' are (`Class(dim, base=10000)`, a float32 table), then loaded as half precision (the table rounded to float16 and typed so)."""

    def init(self, dim, base=10000):
        self.inv_freq = Table(_frequencies(dim, base), "float32", device="cpu")  # (a table made by a constructor starts on the CPU, as torch's does)

    kind = type(name, (), {"__init__": init, "__module__": module})
    made = kind(dim, base)
    if half:
        made.inv_freq = Table([float(_np.float16(v)) for v in made.inv_freq.values], "float16", device="cuda")  # (the loaded model: rounded, and on the GPU)
    return made


class Net:
    def __init__(self, *modules):
        self._modules = list(modules)

    def modules(self):
        return self._modules


def pipe_of(**components):
    return SimpleNamespace(components=components)


def test_why_half_precision_positions_break_long_tracks():
    # The cause, in numbers (numpy rounds a float16 product as a GPU does): the position of frame 2049 IS the position of frame 2048, and the fast rotary channel (frequency 1.0) turns by a
    # whole radian per frame, so two neighbouring frames get the same angle; in float32 they differ by exactly the one radian they should.
    assert _np.float16(2049) == _np.float16(2048) and _np.float16(2051) == _np.float16(2052)
    assert _np.float32(2049) - _np.float32(2048) == 1.0
    angles = lambda dtype: [float((dtype(p) * dtype(1.0))) for p in range(2040, 2060)]  # position x the fastest frequency
    assert len(set(angles(_np.float16))) < len(set(angles(_np.float32))), "half precision merges neighbouring frames past 2048; float32 keeps every one"


def test_the_position_tables_of_stable_audios_transformer_and_decoder_go_back_to_float32():
    transformer, decoder = make_rotary("StableAudio3RotaryEmbedding"), make_rotary("RotaryEmbedding", "diffusers.models.autoencoders.autoencoder_same", dim=32)
    rounded = (transformer.inv_freq.tolist(), decoder.inv_freq.tolist())
    assert RD.keep_rotary_in_float32(pipe_of(transformer=Net(transformer), vae=Net(decoder)), FakeTorch) == 2
    for module, dim, before in ((transformer, 64, rounded[0]), (decoder, 32, rounded[1])):
        assert module.inv_freq.dtype == "float32" and module.inv_freq.device == "cuda", "float32, and still where the model is"
        assert module.inv_freq.tolist() == _frequencies(dim), "the exact table from the class's own formula, not the half-precision one"
        assert module.inv_freq.tolist() != before, "(and the rounded one was different: or this proves nothing)"


def test_only_diffusers_own_tables_in_half_precision_are_changed():
    text_encoder = make_rotary("T5GemmaRotaryEmbedding", "transformers.models.t5gemma.modeling_t5gemma")  # the text encoder computes its own in float32: not ours
    other = make_rotary("SomeOtherRotary")  # a diffusers class this is not about
    namesake = make_rotary("RotaryEmbedding", "some_other_library.layers")  # the same NAME as the decoder's, from a library that is not diffusers: its constructor is not ours to call
    done = make_rotary("RotaryEmbedding", "diffusers.models.autoencoders.autoencoder_same", half=False)  # already float32
    same = done.inv_freq
    before = (text_encoder.inv_freq, other.inv_freq, namesake.inv_freq)
    assert RD.keep_rotary_in_float32(pipe_of(text_encoder=Net(text_encoder), a=Net(other), b=Net(namesake), vae=Net(done)), FakeTorch) == 0
    assert (text_encoder.inv_freq, other.inv_freq, namesake.inv_freq) == before and done.inv_freq is same


def test_a_table_that_is_not_the_default_one_is_left_alone_and_said_so(caplog):
    odd = make_rotary("StableAudio3RotaryEmbedding", base=500)  # not the base 10000 the class would recompute it with: recomputing would change the model
    was = odd.inv_freq
    with caplog.at_level("WARNING", logger="studio.pipelines.real_music_diffusers"):
        assert RD.keep_rotary_in_float32(pipe_of(transformer=Net(odd)), FakeTorch) == 0
    assert odd.inv_freq is was and "not the default one" in caplog.text


def test_a_pipeline_without_components_or_models_is_left_alone():
    assert RD.keep_rotary_in_float32(SimpleNamespace(), FakeTorch) == 0
    assert RD.keep_rotary_in_float32(pipe_of(scheduler=object()), FakeTorch) == 0


def test_loading_keeps_the_tables_in_float32_after_the_pipeline_is_on_its_device(stand_in, monkeypatch):
    seen = []
    monkeypatch.setattr(RD, "keep_rotary_in_float32", lambda pipe, torch: seen.append((pipe.device, torch)) or 1)
    RD.RealStableAudioMusic("x", hub_mode="offline", device="cpu", dtype="float16").load()
    assert seen == [("cpu", FakeTorch)], "asked once, for the pipeline that was loaded, once it is on its device (the weights' precision does not matter to it)"


# ------------------------------------------------------------------ the precision setting, as a way out if a long track is still garbled
def test_the_stable_audio_precision_is_a_setting_that_reaches_the_worker_and_only_its_pipeline(monkeypatch):
    assert Settings.from_env({}).music_stable_audio_dtype == ""
    assert Settings.from_env({"STUDIO_MUSIC_STABLE_AUDIO_DTYPE": " Float32 "}).music_stable_audio_dtype == "float32"
    with pytest.raises(ConfigError, match="STUDIO_MUSIC_STABLE_AUDIO_DTYPE.*float16, bfloat16 or float32"):
        Settings.from_env({"STUDIO_MUSIC_STABLE_AUDIO_DTYPE": "int8"})
    monkeypatch.delenv("STUDIO_MUSIC_STABLE_AUDIO_DTYPE", raising=False)
    settings = Settings.from_env({"STUDIO_MUSIC_STABLE_AUDIO_DTYPE": "float32"})
    assert worker_env(settings, "music", STABLE)["STUDIO_MUSIC_STABLE_AUDIO_DTYPE"] == "float32"
    assert "STUDIO_MUSIC_STABLE_AUDIO_DTYPE" not in worker_env(settings, "image"), "only a music worker is told"
    assert RD.RealStableAudioMusic("x").dtype == "float16", "not set: the model's own default"
    monkeypatch.setenv("STUDIO_MUSIC_STABLE_AUDIO_DTYPE", "float32")
    assert RD.RealStableAudioMusic("x").dtype == "float32"
    assert RD.RealStableAudioMusic("x", dtype="bfloat16").dtype == "bfloat16", "an explicit precision (a test with a tiny model) wins"
    assert RD.RealAceStepMusic("x").dtype == "bfloat16", "ACE-Step is not affected: its own positions are made in float32"


def test_the_factory_gives_each_model_its_own_pipeline_class_and_the_probe_says_what_is_missing(monkeypatch):
    from studio.pipelines import _real_music
    from studio.pipelines.real_music import RealMusicPipeline
    assert (_real_music(""), _real_music(MINIMAX), _real_music(STABLE), _real_music(ACE)) == (RealMusicPipeline, RealMusicPipeline, RD.RealStableAudioMusic, RD.RealAceStepMusic)
    assert (RD.RealStableAudioMusic.class_name, RD.RealAceStepMusic.class_name) == ("StableAudio3Pipeline", "AceStepPipeline")
    with pytest.raises(RD.PipelineUnavailable) as info:  # (this machine has no torch, which is what the real probe says first)
        RD.RealAceStepMusic.probe()
    assert info.value.message and info.value.hint


def test_the_stand_in_for_diffusers_missing_a_pipeline_class_is_told_in_words(monkeypatch):
    import sys
    import types
    fake_torch, fake_diffusers = types.ModuleType("torch"), types.ModuleType("diffusers")
    fake_diffusers.__version__ = "0.39.0"
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "diffusers", fake_diffusers)
    with pytest.raises(RD.PipelineUnavailable) as info:
        RD.import_runtime("StableAudio3Pipeline", "Stable Audio 3.0")
    assert "diffusers 0.39.0 does not provide the Stable Audio 3.0 pipeline (StableAudio3Pipeline)" in info.value.message and "0.40.0" in info.value.hint
