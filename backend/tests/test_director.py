"""The Creative director (`studio/director.py`, DESIGN.md §54), with a scripted language model and scripted runs: no Ollama, no pictures, no queue.

What these protect, in a person's terms:
  - **it does what it says, in order**: plan, make, judge, refine the best half, judge again, and show the best few, ranked by the judge's score with a later round first on a tie;
  - **it does not pretend**: with no vision model the pictures are made but not judged, and the session says so and stops after the first round instead of refining blind;
  - **nothing a person made is lost to a failure**: a run that fails leaves the others going, a full queue is waited out, a judge that stops answering still leaves the pictures, ranked as far as
    they were judged, and a restart of the studio carries the session on from where it was;
  - **nothing is done behind the person's back**: Cancel stops what is waiting and keeps what was made, and only Keep best pins anything;
  - **the model's answers are read carefully**: cleaned, cut, clamped, and an answer that is not the asked shape is an error in words and not a broken session.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from PIL import Image

from studio import director as D
from studio import imagemodels as IM
from studio.builder.ollama import ChatPiece, OllamaError
from studio.docstore import DocStore
from studio.looks import LookStore


# ---------------------------------------------------------------------------------------------------------------- the stand-ins
class Builder:
    """The Prompt builder's service, scripted: what it can do, and an answer for each kind of question (the plan, the judge). `plans` and `judgements` are consumed in order; an `OllamaError` in
    either is raised instead of an answer."""

    def __init__(self, *, vision: bool = True, configured: bool = True, plans: Optional[list] = None, judgements: Optional[list] = None):
        self.fake, self.configured, self._vision = False, configured, vision
        self.plans = list(plans if plans is not None else [plan(3)])
        self.judgements = list(judgements or [])
        self.asked: list[tuple[str, str, list]] = []  # (the model, the kind of question, the messages)

    def probe(self):
        self.looked = True
        return SimpleNamespace(vision=self._vision)

    looked = False

    def cached(self):
        """What was last found out, never a call: nothing until something has looked."""
        return {"vision": self._vision if self.looked else None}

    def model_for(self, has_pictures: bool) -> str:
        return "vision-model" if has_pictures else "words-model"

    def chat(self, model, messages, *, think, schema):
        assert think is False  # a step must take seconds, not a minute of thinking
        kind = "plan" if "directions" in schema["properties"] else "judge"
        self.asked.append((model, kind, messages))
        queue = self.plans if kind == "plan" else self.judgements
        answer = queue.pop(0) if queue else (judgement(5) if kind == "judge" else plan(3))
        if isinstance(answer, Exception):
            raise answer
        return [ChatPiece("content", answer[:7]), ChatPiece("content", answer[7:]), ChatPiece("done")]


def plan(n: int, prefix: str = "Direction") -> str:
    return json.dumps({"directions": [{"title": f"{prefix} {i}", "prompt": f"{prefix} {i}: a lighthouse, variation {i}", "negative": "blur" if i == 1 else ""} for i in range(1, n + 1)]})


def judgement(score: int, *, next_prompt: str = "a better lighthouse", problems: str = "a bit flat") -> str:
    return json.dumps({"score": score, "strengths": "good light", "problems": problems, "next_prompt": next_prompt})


class Runs:
    """The runs, scripted: each `make` returns a run id; a run becomes done after `delay` calls to `status`, unless it is told to fail. A picture is a small real PNG."""

    def __init__(self, delay: int = 1, full_for: int = 0, fail: Optional[set] = None):
        self.made: list[dict[str, Any]] = []
        self.kept: list[str] = []
        self.cancelled: list[str] = []
        self.delay, self.full_for, self.fail = delay, full_for, fail or set()
        self._polls: dict[str, int] = {}
        self.full_left = full_for

    async def make(self, prompt, negative, image_model, aspect, seed):
        if self.full_left:
            self.full_left -= 1
            raise D.QueueFull()
        run_id = f"run{len(self.made):04d}"
        self.made.append({"run_id": run_id, "prompt": prompt, "negative": negative, "image_model": image_model, "aspect": aspect, "seed": seed})
        return run_id

    def status(self, run_id):
        self._polls[run_id] = self._polls.get(run_id, 0) + 1
        if run_id in self.cancelled:
            return {"status": "canceled", "image_id": None, "error": None}
        if self._polls[run_id] <= self.delay:
            return {"status": "running", "image_id": None, "error": None}
        index = int(run_id[3:])
        if index in self.fail:
            return {"status": "failed", "image_id": None, "error": "Ran out of memory while generating."}
        return {"status": "done", "image_id": f"{index:032x}", "error": None}

    def picture(self, image_id):
        out = io.BytesIO()
        Image.new("RGB", (64, 36), (10, 20, 30)).save(out, format="PNG")
        return out.getvalue()

    async def cancel(self, run_id):
        self.cancelled.append(run_id)

    async def keep(self, run_id):
        self.kept.append(run_id)


def service(tmp_path, builder=None, runs=None, **kwargs):
    store = DocStore(tmp_path / "director")
    looks = LookStore(DocStore(tmp_path / "looks"))
    return D.DirectorService(store, builder or Builder(), runs or Runs(), looks, **kwargs)


async def run_to_end(svc: D.DirectorService, doc_id: str, limit: int = 200) -> dict[str, Any]:
    for _ in range(limit):
        await svc.tick()
        doc = svc.store.get(doc_id)
        if doc["status"] in D.FINISHED:
            return doc
    raise AssertionError(f"the session is still {doc['status']!r} after {limit} ticks: {doc['message']}")


def start(svc, **body):
    return svc.create({"goal": "a lighthouse at dusk", **body})


# ---------------------------------------------------------------------------------------------------------------- reading the model's answers
def test_a_plan_is_cleaned_cut_and_deduplicated():
    raw = json.dumps({"directions": [
        {"title": "  First \n one ", "prompt": "  A lighthouse,\n   at dusk. ", "negative": " blur "},
        {"title": "Same words", "prompt": "a lighthouse, at dusk."},  # (the same prompt in other case: dropped)
        {"title": "", "prompt": "A storm over the sea"},
        {"title": "No words", "prompt": "   "},
        "not an object",
        {"title": "x" * 200, "prompt": "p" * 2000},
    ]})
    got = D.read_plan(raw, 3)
    assert [d["title"] for d in got] == ["First one", "Direction 2", "x" * 60]
    assert got[0] == {"title": "First one", "prompt": "A lighthouse, at dusk.", "negative": "blur"}
    assert len(got[2]["prompt"]) == 900 and got[1]["negative"] == ""
    assert len(D.read_plan(raw, 2)) == 2  # at most as many as were asked for


@pytest.mark.parametrize("text", ["not json", "{}", json.dumps({"directions": "x"}), json.dumps({"directions": []}), json.dumps({"directions": [{"title": "t"}]})])
def test_a_plan_with_nothing_usable_is_an_error_in_words(text):
    with pytest.raises(OllamaError) as caught:
        D.read_plan(text, 3)
    assert caught.value.kind == "bad_answer" and caught.value.message.startswith("The model")


@pytest.mark.parametrize("score, expected", [(7, 7), (7.6, 8), (0, 1), (-5, 1), (99, 10), (10, 10)])
def test_a_score_is_a_whole_number_from_1_to_10(score, expected):
    assert D.read_judgement(json.dumps({"score": score, "strengths": "", "problems": "", "next_prompt": ""}))["score"] == expected


def test_a_judgement_is_cleaned_and_cut():
    got = D.read_judgement(json.dumps({"score": 6, "strengths": "  good \n light ", "problems": "p" * 900, "next_prompt": "n" * 2000}))
    assert got["strengths"] == "good light" and len(got["problems"]) == 400 and len(got["next_prompt"]) == 900


@pytest.mark.parametrize("text", ["nope", "[]", "{}", json.dumps({"score": "high"}), json.dumps({"score": True}), json.dumps({"score": None}), '{"score": NaN}'])
def test_a_judgement_that_is_not_the_asked_shape_is_an_error_in_words(text):
    with pytest.raises(OllamaError) as caught:
        D.read_judgement(text)
    assert caught.value.kind == "bad_answer" and "judgement" in caught.value.message


def test_the_questions_say_what_is_asked():
    look = {"style": "soft film light", "character": "an old keeper"}
    plan_ask = D.plan_messages("  a lighthouse\n at dusk ", 3, look)
    assert "Write 3 different directions." in plan_ask[1]["content"] and "What the person wants: a lighthouse\n at dusk" in plan_ask[1]["content"]
    assert "an old keeper soft film light" in plan_ask[1]["content"] and "do not repeat it" in plan_ask[1]["content"]
    assert "look" not in D.plan_messages("x", 2, None)[1]["content"]
    judge_ask = D.judge_messages("a lighthouse", "the words", "BASE64", 2)
    assert judge_ask[1]["images"] == ["BASE64"] and "round 2" in judge_ask[1]["content"] and "The goal: a lighthouse" in judge_ask[1]["content"]
    assert D.plan_schema(3)["properties"]["directions"]["maxItems"] == 3 and set(D.JUDGE_SCHEMA["required"]) == {"score", "strengths", "problems", "next_prompt"}


def test_the_picture_the_judge_is_shown_is_small_flat_and_a_jpeg():
    big = io.BytesIO()
    Image.new("RGBA", (3000, 1500), (255, 0, 0, 0)).save(big, format="PNG")  # fully transparent
    shown = Image.open(io.BytesIO(base64.b64decode(D.shrink(big.getvalue()))))
    assert shown.format == "JPEG" and shown.size == (1024, 512)
    assert shown.getpixel((10, 10))[0] > 240 and shown.getpixel((10, 10))[1] > 240  # (transparent becomes white, not black or red)


# ---------------------------------------------------------------------------------------------------------------- choosing
def entry(round_number, order, score, image=True):
    return {"id": f"r{round_number}d{order}", "round": round_number, "order": order, "score": score, "image_id": f"{round_number}{order}" if image else None}


def test_rank_puts_the_best_first_a_later_round_before_an_earlier_one_on_a_tie():
    entries = [entry(1, 1, 7), entry(1, 2, 9), entry(2, 1, 9), entry(1, 3, 4), entry(2, 2, 7)]
    assert [e["id"] for e in D.rank(entries)] == ["r2d1", "r1d2", "r2d2", "r1d1", "r1d3"]


def test_rank_leaves_out_what_was_not_judged_or_not_made():
    assert [e["id"] for e in D.rank([entry(1, 1, None), entry(1, 2, 5, image=False), entry(1, 3, 3)])] == ["r1d3"]


@pytest.mark.parametrize("directions, expected", [(2, 1), (3, 2), (4, 2)])
def test_the_best_half_of_the_directions_go_on_and_at_least_one(directions, expected):
    entries = [entry(1, n, 10 - n) for n in range(1, directions + 1)]
    assert len(D.winners(entries, 1, directions)) == expected
    assert D.winners(entries, 1, directions)[0]["order"] == 1


def test_only_the_round_asked_for_is_considered():
    entries = [entry(1, 1, 9), entry(2, 1, 3)]
    assert [e["id"] for e in D.winners(entries, 2, 3)] == ["r2d1"]


# ---------------------------------------------------------------------------------------------------------------- starting a session
def test_it_needs_the_prompt_builders_model(tmp_path):
    svc = service(tmp_path, Builder(configured=False))
    assert svc.available()["available"] is False and "Ollama" in svc.available()["reason"]
    with pytest.raises(D.DirectorRefused) as caught:
        start(svc)
    assert caught.value.status == 409 and caught.value.code == "director_unavailable"


def test_it_says_when_it_cannot_judge(tmp_path):
    blind = service(tmp_path, Builder(vision=False)).available()
    assert blind["available"] and blind["judges"] is False and "STUDIO_OLLAMA_VISION_MODEL" in blind["judge_note"]
    seeing = service(tmp_path / "other", Builder(vision=True)).available()
    assert seeing["judges"] is True and seeing["judge_note"] is None


def test_the_capabilities_never_ask_ollama_and_say_unknown_until_something_has_looked(tmp_path):
    builder = Builder(vision=False)
    svc = service(tmp_path, builder)
    cheap = svc.available(ask=False)
    assert cheap["available"] is True and cheap["judges"] is None and cheap["judge_note"] is None and builder.looked is False  # (not known yet: no note, no call)
    assert svc.available()["judges"] is False and builder.looked is True
    again = svc.available(ask=False)  # (now it is known, without another call)
    assert again["judges"] is False and "STUDIO_OLLAMA_VISION_MODEL" in again["judge_note"]


@pytest.mark.parametrize("body, code", [
    ({}, "no_goal"), ({"goal": "   "}, "no_goal"), ({"goal": "x" * 2001}, "goal_too_long"),
    ({"goal": "a", "directions": 1}, "bad_directions"), ({"goal": "a", "directions": 5}, "bad_directions"), ({"goal": "a", "directions": True}, "bad_directions"),
    ({"goal": "a", "directions": "3"}, "bad_directions"), ({"goal": "a", "rounds": 0}, "bad_rounds"), ({"goal": "a", "rounds": 4}, "bad_rounds"),
    ({"goal": "a", "keep": 0}, "bad_keep"), ({"goal": "a", "keep": 5}, "bad_keep"), ({"goal": "a", "look_id": "f" * 32}, "unknown_look"), ({"goal": "a", "look_id": "../x"}, "unknown_look"),
])
def test_a_session_that_cannot_start_is_told_why(tmp_path, body, code):
    with pytest.raises(D.DirectorRefused) as caught:
        service(tmp_path).create(body)
    assert caught.value.code == code and caught.value.status == 422 and caught.value.message


def test_a_session_starts_with_the_defaults_and_a_seed_of_its_own(tmp_path):
    doc = start(service(tmp_path))
    assert doc["status"] == "planning" and doc["round"] == 0 and doc["entries"] == [] and doc["best"] == [] and doc["judges"] is True
    assert doc["options"] == {"directions": 3, "rounds": 2, "keep": 3, "image_model": "", "aspect": "16:9", "look_id": None}
    assert len(doc["id"]) == 32 and doc["goal"] == "a lighthouse at dusk" and isinstance(doc["seed"], int)


def test_the_goal_is_tidied(tmp_path):
    assert start(service(tmp_path), goal="  a  lighthouse \n at dusk ")["goal"] == "a lighthouse at dusk"


def test_the_model_and_the_shape_are_checked_against_the_models_own(tmp_path):
    registry = IM.load()
    svc = service(tmp_path, image_models=registry)
    assert start(svc, image_model="z-image", aspect="3:2")["options"]["image_model"] == "z-image"
    assert start(svc, image_model="qwen-image-2.1")["options"]["image_model"] == ""  # (the studio's own is named by none)
    with pytest.raises(D.DirectorRefused) as unknown:
        start(svc, image_model="flux-9")
    assert unknown.value.code == "unknown_model" and "flux-9" in unknown.value.message
    with pytest.raises(D.DirectorRefused) as shape:
        start(svc, image_model="z-image", aspect="21:9")
    assert shape.value.code == "bad_aspect" and "Z-Image has no shape '21:9'" in shape.value.message


def test_there_is_a_limit_on_how_many_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "SESSIONS_MAX", 2)
    svc = service(tmp_path)
    start(svc)
    start(svc)
    with pytest.raises(D.DirectorRefused) as caught:
        start(svc)
    assert caught.value.code == "too_many_sessions"


# ---------------------------------------------------------------------------------------------------------------- a whole session
def test_a_whole_session_plans_makes_judges_refines_and_ranks(tmp_path):
    builder = Builder(judgements=[judgement(5, next_prompt="one"), judgement(9, next_prompt="two"), judgement(7, next_prompt="three"), judgement(8), judgement(6)])
    runs = Runs()
    svc = service(tmp_path, builder, runs)
    doc = asyncio.run(run_to_end(svc, start(svc)["id"]))
    assert doc["status"] == "done" and doc["round"] == 2 and doc["error"] is None
    # round 1: three directions, each a run, each with the seed its place gives it
    first = [e for e in doc["entries"] if e["round"] == 1]
    assert [e["title"] for e in first] == ["Direction 1", "Direction 2", "Direction 3"] and [e["score"] for e in first] == [5, 9, 7]
    assert [m["prompt"] for m in runs.made[:3]] == [f"Direction {i}: a lighthouse, variation {i}" for i in (1, 2, 3)]
    assert runs.made[0]["negative"] == "blur" and runs.made[1]["negative"] == ""
    # round 2: the best two (9 and 7) go round again, with the words the judge wrote for them, and their parent is named
    second = [e for e in doc["entries"] if e["round"] == 2]
    assert [(e["parent"], e["prompt"]) for e in second] == [("r1d2", "two"), ("r1d3", "three")]
    assert [m["prompt"] for m in runs.made[3:]] == ["two", "three"]
    assert [e["score"] for e in second] == [8, 6]
    # the best three, across both rounds, best first
    assert doc["best"] == ["r1d2", "r2d1", "r1d3"] and "the best 3 are shown first" in doc["message"] and "5 pictures in 2 rounds" in doc["message"]
    assert len({m["seed"] for m in runs.made}) == 5  # (no two pictures share a seed)


def test_the_questions_go_to_the_right_model_and_the_judge_is_shown_the_picture(tmp_path):
    builder = Builder()
    svc = service(tmp_path, builder)
    asyncio.run(run_to_end(svc, start(svc, rounds=1, directions=2)["id"]))
    models = [(model, kind) for model, kind, _ in builder.asked]
    assert models[0] == ("words-model", "plan") and all(m == ("vision-model", "judge") for m in models[1:]) and len(models) == 3  # (a plan, then two judgements)
    judge = builder.asked[1][2]
    assert len(judge[1]["images"]) == 1 and judge[1]["images"][0]  # the picture goes with the question


def test_one_round_is_one_round_and_makes_no_refined_pictures(tmp_path):
    svc = service(tmp_path)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    assert doc["round"] == 1 and len(doc["entries"]) == 3 and len(doc["best"]) == 3


def test_three_rounds_go_round_three_times_with_the_best_half_each_time(tmp_path):
    svc = service(tmp_path, Builder(plans=[plan(4)]))
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=3, directions=4)["id"]))
    assert [sum(1 for e in doc["entries"] if e["round"] == n) for n in (1, 2, 3)] == [4, 2, 2]
    assert len(doc["best"]) == 3 and doc["status"] == "done"


def test_the_best_few_are_as_many_as_asked_for_and_never_more_than_were_judged(tmp_path):
    svc = service(tmp_path)
    assert len(asyncio.run(run_to_end(svc, start(svc, rounds=1, keep=1)["id"]))["best"]) == 1
    assert len(asyncio.run(run_to_end(svc, start(svc, rounds=1, directions=2, keep=4)["id"]))["best"]) == 2


def test_a_look_is_added_to_every_prompt_by_the_studio_and_the_model_is_told_of_it(tmp_path):
    builder, runs = Builder(), Runs()
    svc = service(tmp_path, builder, runs)
    clean, _ = __import__("studio.looks", fromlist=["check_look"]).check_look({"name": "Noir", "style": "grainy black and white", "character": "an old keeper"})
    look = svc.looks.create(clean)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1, look_id=look["id"])["id"]))
    assert runs.made[0]["prompt"] == "Direction 1: a lighthouse, variation 1. An old keeper. Grainy black and white."
    assert "grainy black and white" in builder.asked[0][2][1]["content"]
    view = svc.view(doc)
    assert view["look"] == {"id": look["id"], "name": "Noir"} and view["entries"][0]["sent"] == runs.made[0]["prompt"] and view["entries"][0]["prompt"] == "Direction 1: a lighthouse, variation 1"


def test_the_model_and_the_shape_reach_the_runs(tmp_path):
    runs = Runs()
    svc = service(tmp_path, runs=runs, image_models=IM.load())
    asyncio.run(run_to_end(svc, start(svc, rounds=1, image_model="ernie-image", aspect="1:1")["id"]))
    assert {(m["image_model"], m["aspect"]) for m in runs.made} == {("ernie-image", "1:1")}


# ---------------------------------------------------------------------------------------------------------------- when things go wrong
def test_a_full_queue_is_waited_out_not_failed(tmp_path):
    runs = Runs(full_for=4)  # the first few attempts find no room
    svc = service(tmp_path, runs=runs)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    assert doc["status"] == "done" and len(runs.made) == 3 and all(e["state"] == "judged" for e in doc["entries"])


def test_one_run_that_fails_leaves_the_others_going(tmp_path):
    runs = Runs(fail={1})
    svc = service(tmp_path, runs=runs)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    assert doc["status"] == "done"
    failed = [e for e in doc["entries"] if e["state"] == "failed"]
    assert len(failed) == 1 and failed[0]["error"] == "Ran out of memory while generating." and failed[0]["image_id"] is None
    assert len(doc["best"]) == 2 and failed[0]["id"] not in doc["best"]


def test_when_no_picture_can_be_made_the_session_fails_and_says_why(tmp_path):
    svc = service(tmp_path, runs=Runs(fail={0, 1, 2}))
    doc = asyncio.run(run_to_end(svc, start(svc)["id"]))
    assert doc["status"] == "failed" and doc["error"]["message"] == "Ran out of memory while generating." and "history" in doc["error"]["hint"]


def test_without_a_vision_model_the_pictures_are_made_and_not_judged_and_it_stops_after_one_round(tmp_path):
    builder = Builder(vision=False)
    svc = service(tmp_path, builder)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=3)["id"]))
    assert doc["status"] == "done" and doc["round"] == 1 and len(doc["entries"]) == 3 and doc["best"] == []
    assert all(e["score"] is None for e in doc["entries"]) and "were not judged (no vision model)" in doc["message"]
    assert [kind for _, kind, _ in builder.asked] == ["plan"]  # the judge was never asked, and nothing was refined blind


def test_a_judge_that_answers_badly_once_is_asked_again(tmp_path):
    builder = Builder(judgements=[json.dumps({"score": "high"}), judgement(8)])
    svc = service(tmp_path, builder)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    assert doc["status"] == "done" and doc["entries"][0]["score"] == 8 and doc["retries"] == 0


def test_a_judge_that_stops_answering_leaves_the_pictures_ranked_as_far_as_they_were_judged(tmp_path):
    down = OllamaError("unreachable", "Can't reach the Ollama server.", "Check that Ollama is running.")
    builder = Builder(judgements=[judgement(9), down, down])
    svc = service(tmp_path, builder)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=2)["id"]))
    assert doc["status"] == "done" and doc["best"] == ["r1d1"]  # the one that was judged; the others are shown, not ranked
    assert doc["message"].startswith("The judge stopped answering (Can't reach the Ollama server.)")
    unjudged = [e for e in doc["entries"] if e["score"] is None]
    assert len(unjudged) == 2 and all(e["problems"].startswith("Not judged:") for e in unjudged) and doc["round"] == 1  # and it did not go round again


def test_a_plan_that_cannot_be_got_fails_the_session_with_the_models_words(tmp_path):
    down = OllamaError("unreachable", "Can't reach the Ollama server.", "Check that Ollama is running.")
    svc = service(tmp_path, Builder(plans=[down, down]))
    doc = asyncio.run(run_to_end(svc, start(svc)["id"]))
    assert doc["status"] == "failed" and doc["error"] == {"message": "Can't reach the Ollama server.", "hint": "Check that Ollama is running."} and doc["entries"] == []


def test_a_plan_that_is_bad_once_is_asked_again(tmp_path):
    svc = service(tmp_path, Builder(plans=["not json", plan(2)]))
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    assert doc["status"] == "done" and len(doc["entries"]) == 2


def test_a_picture_that_cannot_be_read_is_shown_not_judged_and_does_not_stop_the_rest(tmp_path):
    class Gone(Runs):
        def picture(self, image_id):
            return None if image_id.endswith("0") else super().picture(image_id)

    svc = service(tmp_path, runs=Gone())
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    assert doc["status"] == "done" and doc["entries"][0]["score"] is None and "could not be read" in doc["entries"][0]["problems"] and len(doc["best"]) == 2


# ---------------------------------------------------------------------------------------------------------------- stopping, keeping, and a restart
def test_cancel_stops_what_waits_and_keeps_what_was_made(tmp_path):
    runs = Runs(delay=50)
    svc = service(tmp_path, runs=runs)
    doc = start(svc)

    async def go():
        for _ in range(3):
            await svc.tick()
        return await svc.cancel(doc["id"])

    stopped = asyncio.run(go())
    assert stopped["status"] == "canceled" and stopped["message"].startswith("Stopped.") and runs.cancelled == ["run0000", "run0001", "run0002"]
    assert asyncio.run(svc.tick()) == 0  # (a cancelled session is not advanced again)
    assert asyncio.run(svc.cancel(doc["id"]))["status"] == "canceled"  # (and cancelling it again is harmless)


def test_cancel_on_a_finished_session_changes_nothing_and_on_an_unknown_one_says_so(tmp_path):
    svc = service(tmp_path)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    assert asyncio.run(svc.cancel(doc["id"]))["status"] == "done"
    assert asyncio.run(svc.cancel("f" * 32)) is None and asyncio.run(svc.cancel("../x")) is None


def test_keep_best_pins_the_runs_of_the_best_pictures_and_nothing_else(tmp_path):
    runs = Runs()
    svc = service(tmp_path, Builder(judgements=[judgement(3), judgement(9), judgement(6)]), runs)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1, keep=2)["id"]))
    assert runs.kept == []  # (finishing keeps nothing)
    kept = asyncio.run(svc.keep_best(doc["id"]))
    assert kept == ["run0001", "run0002"] and runs.kept == kept
    assert asyncio.run(svc.keep_best("f" * 32)) is None


def test_a_restart_carries_the_session_on_from_where_it_was(tmp_path):
    runs = Runs(delay=3)
    first = service(tmp_path, runs=runs)
    doc = start(first, rounds=1)

    async def some():
        for _ in range(4):
            await first.tick()

    asyncio.run(some())
    midway = first.store.get(doc["id"])
    assert midway["status"] in ("making", "judging") and midway["entries"]
    second = service(tmp_path, runs=runs)  # (a new service on the same folder: the studio was restarted)
    done = asyncio.run(run_to_end(second, doc["id"]))
    assert done["status"] == "done" and len(runs.made) == 3  # not made a second time


def test_a_damaged_session_file_does_not_stop_the_others(tmp_path):
    svc = service(tmp_path)
    good = start(svc, rounds=1)
    (svc.store.root / f"{'a' * 32}.json").write_text("{ not json")
    assert asyncio.run(run_to_end(svc, good["id"]))["status"] == "done"


def test_the_page_is_shown_the_pictures_addresses_and_whether_the_session_is_working(tmp_path):
    svc = service(tmp_path)
    doc = asyncio.run(run_to_end(svc, start(svc, rounds=1)["id"]))
    view = svc.view(doc)
    first = view["entries"][0]
    assert first["url"] == f"/api/images/{first['image_id']}" and first["thumb_url"].endswith("/thumb") and view["active"] is False and view["look"] is None
    assert svc.view(start(svc))["active"] is True


def test_sessions_are_listed_newest_first_and_deleted(tmp_path):
    svc = service(tmp_path)
    a, b = start(svc, goal="first"), start(svc, goal="second")
    svc.store.put(a["id"], {**a, "created_at": "2020-01-01T00:00:00Z"})
    assert [d["goal"] for d in svc.store.all()] == ["second", "first"]
    assert svc.delete(a["id"]) is True and svc.delete(a["id"]) is False and [d["goal"] for d in svc.store.all()] == ["second"] and b["id"]
