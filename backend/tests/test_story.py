"""Story to screen (`studio/story.py`, DESIGN.md §56), with a scripted language model, scripted runs and a scripted film maker: no Ollama, no pictures, no ffmpeg.

What these protect, in a person's terms:
  - **an idea becomes a film, in order**: the storyboard, one picture per scene (all from one seed, in the chosen look), then the film, and the film is described as it was made;
  - **a story keeps what it made**: a scene whose picture fails is tried once more with another seed, a second failure ends the story with the reason, and the pictures made stay in the history;
  - **a film is finished or not there**: a film maker that fails fails the story in words and leaves the pictures; a picture deleted before the film is told as that;
  - **nothing is done behind the person's back**: Cancel stops what is waiting; deleting a story deletes its film and nothing else;
  - **the model's story is read carefully**: cleaned, cut, and an answer with fewer than two scenes (a film needs two pictures to cross-fade) is an error in words.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_director import Builder, Runs
from studio import film as F
from studio import story as S
from studio.builder.ollama import ChatPiece, OllamaError
from studio.docstore import DocStore
from studio.looks import LookStore, check_look

ID = "0123456789abcdef0123456789abcdef"


def story_answer(n=3, title="The keeper") -> str:
    return json.dumps({"title": title, "scenes": [{"title": f"Scene {i}", "caption": f"Something happens {i}.", "prompt": f"An old keeper in a yellow coat, scene {i}", "negative": ""} for i in range(1, n + 1)]})


class StoryBuilder(Builder):
    """The scripted builder, answering the story's question (a schema with `scenes`)."""

    def __init__(self, stories=None, **kwargs):
        super().__init__(**kwargs)
        self.stories = list(stories if stories is not None else [story_answer(3)])

    def chat(self, model, messages, *, think, schema):
        assert think is False
        self.asked.append((model, "story", messages))
        answer = self.stories.pop(0) if self.stories else story_answer(3)
        if isinstance(answer, Exception):
            raise answer
        return [ChatPiece("content", answer[:9]), ChatPiece("content", answer[9:]), ChatPiece("done")]


class Files:
    """Where pictures, music and the film are, scripted: pictures exist as files under tmp_path unless deleted."""

    def __init__(self, root: Path, tracks=None):
        self.root, self.tracks, self.deleted = root, set(tracks or ()), set()

    def picture_path(self, image_id):
        if image_id in self.deleted:
            return None
        path = self.root / f"{image_id}.png"
        path.write_bytes(b"png")
        return path

    def picture_size(self, image_id):
        return (1376, 768)

    def track_path(self, run_id):
        return self.root / f"{run_id}.wav" if run_id in self.tracks else None

    def film_path(self, story_id):
        return self.root / "films" / story_id / "film.mp4"


class Maker:
    """The film maker, scripted: records what it was given and writes a file, or fails."""

    def __init__(self, error=None):
        self.calls, self.error = [], error

    def __call__(self, pictures, out, plan, soundtrack):
        self.calls.append((list(pictures), out, plan, soundtrack))
        if self.error:
            raise self.error
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"a film")
        return 6


def service(tmp_path, builder=None, runs=None, maker=None, tracks=None, **kwargs):
    looks = LookStore(DocStore(tmp_path / "looks"))
    return S.StoryService(DocStore(tmp_path / "story"), builder or StoryBuilder(), runs or Runs(), Files(tmp_path, tracks), looks, maker or Maker(), **kwargs)


async def to_end(svc, doc_id, limit=200):
    for _ in range(limit):
        await svc.tick()
        doc = svc.store.get(doc_id)
        if doc["status"] in S.FINISHED:
            return doc
    raise AssertionError(f"still {doc['status']!r} after {limit} ticks: {doc['message']}")


def start(svc, **body):
    return svc.create({"idea": "an old keeper and the last storm", **body})


# ---------------------------------------------------------------------------------------------------------------- reading the story
def test_a_story_is_cleaned_and_cut():
    raw = json.dumps({"title": "  The \n keeper ", "scenes": [{"title": " One ", "caption": "c" * 300, "prompt": "  A  keeper \n here "}, {"title": "", "caption": "", "prompt": "Second"},
                                                          {"title": "x", "prompt": "   "}, "bad", {"title": "Third", "prompt": "Third picture"}]})
    title, scenes = S.read_story(raw, 2)
    assert title == "The keeper" and [s["title"] for s in scenes] == ["One", "Scene 2"] and scenes[0]["prompt"] == "A keeper here" and len(scenes[0]["caption"]) == 160 and scenes[1]["caption"] == ""


def test_a_story_without_a_title_is_untitled_and_with_too_few_scenes_is_an_error_in_words():
    assert S.read_story(story_answer(2).replace('"The keeper"', '""'), 3)[0] == "Untitled"
    with pytest.raises(OllamaError) as one:
        S.read_story(story_answer(1), 3)
    assert one.value.kind == "bad_answer" and "enough scenes for a film" in one.value.message
    for text in ("nope", "{}", json.dumps({"scenes": "x"})):
        with pytest.raises(OllamaError, match="could not be read as a story"):
            S.read_story(text, 3)


def test_the_story_is_asked_for_in_the_same_words_for_every_character_and_the_look_is_told():
    messages = S.story_messages("an old keeper", 4, {"style": "film light", "character": "a keeper"})
    assert "exactly the same words each time" in messages[0]["content"] and "Write 4 scenes." in messages[1]["content"] and "a keeper film light" in messages[1]["content"]
    assert S.story_schema(5)["properties"]["scenes"]["maxItems"] == 5


# ---------------------------------------------------------------------------------------------------------------- starting
def test_it_needs_the_prompt_builders_model(tmp_path):
    svc = service(tmp_path, StoryBuilder(configured=False))
    assert svc.available()["available"] is False
    with pytest.raises(S.StoryRefused) as caught:
        start(svc)
    assert caught.value.code == "story_unavailable" and caught.value.status == 409


@pytest.mark.parametrize("body, code", [
    ({}, "no_idea"), ({"idea": "  "}, "no_idea"), ({"idea": "x" * 2001}, "idea_too_long"),
    ({"idea": "a", "scenes": 1}, "bad_scenes"), ({"idea": "a", "scenes": 9}, "bad_scenes"), ({"idea": "a", "scenes": True}, "bad_scenes"), ({"idea": "a", "scenes": "5"}, "bad_scenes"),
    ({"idea": "a", "seconds": 1}, "bad_seconds"), ({"idea": "a", "seconds": 11}, "bad_seconds"), ({"idea": "a", "seconds": "4"}, "bad_seconds"),
    ({"idea": "a", "fade": 0.1}, "bad_fade"), ({"idea": "a", "fade": 2}, "bad_fade"), ({"idea": "a", "seconds": 2, "fade": 1.0}, "bad_fade"),
    ({"idea": "a", "motion": "spin"}, "bad_motion"), ({"idea": "a", "look_id": "f" * 32}, "unknown_look"), ({"idea": "a", "music_run_id": "f" * 32}, "unknown_track"),
    ({"idea": "a", "music_run_id": "../x"}, "unknown_track"),
])
def test_a_story_that_cannot_start_is_told_why(tmp_path, body, code):
    with pytest.raises(S.StoryRefused) as caught:
        service(tmp_path).create(body)
    assert caught.value.code == code and caught.value.status == 422 and caught.value.message


def test_a_story_starts_with_the_defaults(tmp_path):
    doc = start(service(tmp_path))
    assert doc["status"] == "planning" and doc["scenes"] == [] and doc["film"] is None and doc["kind"] == "story"
    assert doc["options"] == {"scenes": 5, "seconds": 4.0, "fade": 0.8, "motion": "push", "image_model": "", "aspect": "16:9", "look_id": None, "music_run_id": None}


def test_a_track_that_exists_is_accepted(tmp_path):
    svc = service(tmp_path, tracks={ID})
    assert start(svc, music_run_id=ID)["options"]["music_run_id"] == ID


def test_there_is_a_limit_on_how_many_stories(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STORIES_MAX", 1)
    svc = service(tmp_path)
    start(svc)
    with pytest.raises(S.StoryRefused) as caught:
        start(svc)
    assert caught.value.code == "too_many_stories"


# ---------------------------------------------------------------------------------------------------------------- a whole story
def test_a_whole_story_is_written_pictured_and_made_into_a_film(tmp_path):
    runs, maker = Runs(), Maker()
    svc = service(tmp_path, runs=runs, maker=maker)
    doc = asyncio.run(to_end(svc, start(svc, seconds=3, fade=0.5, motion="drift")["id"]))
    assert doc["status"] == "done" and doc["title"] == "The keeper" and doc["error"] is None
    assert [s["state"] for s in doc["scenes"]] == ["made"] * 3 and [s["caption"] for s in doc["scenes"]][0] == "Something happens 1."
    assert len({m["seed"] for m in runs.made}) == 1  # (one seed for every scene)
    assert [m["prompt"] for m in runs.made] == [f"An old keeper in a yellow coat, scene {i}" for i in (1, 2, 3)]
    pictures, out, plan, soundtrack = maker.calls[0]
    assert len(pictures) == 3 and out == tmp_path / "films" / doc["id"] / "film.mp4" and soundtrack is None
    assert (plan.width, plan.height, plan.scenes, plan.seconds, plan.fade, plan.motion) == (1280, 714, 3, 3.0, 0.5, "drift")
    assert doc["film"] == {"seconds": 8.0, "width": 1280, "height": 714, "bytes": 6, "music": False} and "8 seconds long, 3 pictures" in doc["message"]


def test_a_chosen_track_goes_under_the_film(tmp_path):
    maker = Maker()
    svc = service(tmp_path, maker=maker, tracks={ID})
    doc = asyncio.run(to_end(svc, start(svc, music_run_id=ID)["id"]))
    assert maker.calls[0][3] == tmp_path / f"{ID}.wav" and doc["film"]["music"] is True and "and music" in doc["message"]


def test_a_look_is_added_to_every_scene_by_the_studio(tmp_path):
    runs = Runs()
    svc = service(tmp_path, runs=runs)
    clean, _ = check_look({"name": "Noir", "style": "grainy black and white", "character": ""})
    look = svc.looks.create(clean)
    doc = asyncio.run(to_end(svc, start(svc, look_id=look["id"])["id"]))
    assert runs.made[0]["prompt"] == "An old keeper in a yellow coat, scene 1. Grainy black and white."
    view = svc.view(doc)
    assert view["look"] == {"id": look["id"], "name": "Noir"} and view["scenes"][0]["sent"] == runs.made[0]["prompt"]


def test_the_model_and_shape_reach_the_runs(tmp_path):
    from studio import imagemodels as IM

    runs = Runs()
    svc = service(tmp_path, runs=runs, image_models=IM.load())
    asyncio.run(to_end(svc, start(svc, image_model="z-image", aspect="3:2")["id"]))
    assert {(m["image_model"], m["aspect"]) for m in runs.made} == {("z-image", "3:2")}
    with pytest.raises(S.StoryRefused, match="Z-Image has no shape '21:9'"):
        start(svc, image_model="z-image", aspect="21:9")


def test_the_storyboard_is_asked_of_the_words_model(tmp_path):
    builder = StoryBuilder()
    svc = service(tmp_path, builder)
    asyncio.run(to_end(svc, start(svc)["id"]))
    assert builder.asked[0][0] == "words-model"


# ---------------------------------------------------------------------------------------------------------------- when things go wrong
def test_a_full_queue_is_waited_out(tmp_path):
    runs = Runs(full_for=5)
    svc = service(tmp_path, runs=runs)
    assert asyncio.run(to_end(svc, start(svc)["id"]))["status"] == "done" and len(runs.made) == 3


def test_a_scene_whose_picture_fails_is_tried_once_more_with_another_seed(tmp_path):
    runs = Runs(fail={1})  # the second run fails, the retry (the fourth run) does not
    svc = service(tmp_path, runs=runs)
    doc = asyncio.run(to_end(svc, start(svc)["id"]))
    assert doc["status"] == "done" and len(runs.made) == 4
    assert doc["scenes"][1]["tries"] == 2 and doc["scenes"][1]["state"] == "made"
    assert runs.made[3]["prompt"] == runs.made[1]["prompt"] and runs.made[3]["seed"] == runs.made[1]["seed"] + 1000


def test_a_scene_that_fails_twice_ends_the_story_with_the_reason_and_keeps_the_pictures(tmp_path):
    runs = Runs(fail={1, 3})
    svc = service(tmp_path, runs=runs)
    doc = asyncio.run(to_end(svc, start(svc)["id"]))
    assert doc["status"] == "failed" and doc["message"] == "Scene 2 (Scene 2) could not be made." and doc["film"] is None
    assert doc["error"]["message"] == "Ran out of memory while generating." and "history" in doc["error"]["hint"]


def test_a_story_the_model_cannot_write_fails_with_its_words(tmp_path):
    down = OllamaError("unreachable", "Can't reach the Ollama server.", "Check that Ollama is running.")
    svc = service(tmp_path, StoryBuilder(stories=[down, down]))
    doc = asyncio.run(to_end(svc, start(svc)["id"]))
    assert doc["status"] == "failed" and doc["error"] == {"message": "Can't reach the Ollama server.", "hint": "Check that Ollama is running."}


def test_a_story_that_is_bad_once_is_asked_again(tmp_path):
    svc = service(tmp_path, StoryBuilder(stories=["not json", story_answer(2)]))
    assert len(asyncio.run(to_end(svc, start(svc)["id"]))["scenes"]) == 2


def test_a_film_maker_that_fails_fails_the_story_in_words_and_leaves_the_pictures(tmp_path):
    svc = service(tmp_path, maker=Maker(F.FilmError("ffmpeg could not make the film (exit code 1).", "The message is ffmpeg's own.")))
    doc = asyncio.run(to_end(svc, start(svc)["id"]))
    assert doc["status"] == "failed" and doc["message"] == "The film could not be made." and doc["film"] is None
    assert doc["error"]["message"].startswith("ffmpeg could not make the film") and all(s["state"] == "made" for s in doc["scenes"])


def test_a_picture_deleted_before_the_film_is_told_as_that(tmp_path):
    svc = service(tmp_path)

    async def go():
        doc = start(svc)
        while svc.store.get(doc["id"])["status"] != "assembling":  # (every picture is made; the film is next)
            await svc.tick()
        svc.files.deleted.add(svc.store.get(doc["id"])["scenes"][0]["image_id"])
        return await to_end(svc, doc["id"])

    doc = asyncio.run(go())
    assert doc["status"] == "failed" and doc["message"] == "A picture of the story is gone." and "Make the story again" in doc["error"]["hint"]


# ---------------------------------------------------------------------------------------------------------------- stopping, deleting, restarting
def test_cancel_stops_what_waits(tmp_path):
    runs = Runs(delay=50)
    svc = service(tmp_path, runs=runs)
    doc = start(svc)

    async def go():
        for _ in range(3):
            await svc.tick()
        return await svc.cancel(doc["id"])

    stopped = asyncio.run(go())
    assert stopped["status"] == "canceled" and runs.cancelled == ["run0000", "run0001", "run0002"] and asyncio.run(svc.tick()) == 0
    assert asyncio.run(svc.cancel("f" * 32)) is None


def test_deleting_a_story_deletes_its_film_and_nothing_else(tmp_path):
    svc = service(tmp_path)
    doc = asyncio.run(to_end(svc, start(svc)["id"]))
    film = svc.files.film_path(doc["id"])
    assert film.exists()
    other = start(svc)
    assert svc.delete(doc["id"]) is True and not film.parent.exists() and svc.store.get(doc["id"]) is None and svc.store.get(other["id"]) is not None
    assert svc.delete(doc["id"]) is False and svc.delete("../x") is False


def test_a_restart_carries_the_story_on(tmp_path):
    runs = Runs(delay=3)
    first = service(tmp_path, runs=runs)
    doc = start(first)

    async def some():
        for _ in range(4):
            await first.tick()

    asyncio.run(some())
    second = service(tmp_path, runs=runs)
    assert asyncio.run(to_end(second, doc["id"]))["status"] == "done" and len(runs.made) == 3


def test_the_page_is_shown_the_pictures_the_film_and_whether_it_is_working(tmp_path):
    svc = service(tmp_path)
    doc = asyncio.run(to_end(svc, start(svc)["id"]))
    view = svc.view(doc)
    assert view["scenes"][0]["url"].startswith("/api/images/") and view["film"]["url"] == f"/api/stories/{doc['id']}/film" and view["active"] is False
    assert svc.view(start(svc))["active"] is True and svc.view(start(svc))["film"] is None
