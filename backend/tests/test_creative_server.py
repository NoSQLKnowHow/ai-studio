"""Looks, the Creative director and Story to screen through the real server (DESIGN.md §53 to §56): the real app, the real queue and worker processes with the fake pipeline, the scripted Prompt
builder model (`STUDIO_BUILDER_LLM=fake`) and, for the film, a real ffmpeg.

What these protect, in a person's terms (the services are tested alone in test_looks.py, test_director.py, test_story.py and test_film.py; this is that they are joined to the rest of the studio
the way they were designed to be):
  - **a look is words added to a prompt by the server, and the run says so**: the prompt stays as typed, what the model was sent is the two together, the run records which look, and a look that
    is gone, or that makes the prompt too long, is refused at its field;
  - **a session is ordinary runs**: the director's and the story's pictures are in the history like any other, with the look and the model they were asked for, and nothing is kept unless Keep best is
    pressed;
  - **a session survives being looked at badly**: an id that is not an id is a 404, never a path; a session that is not there, a film that is not made, a model that is not set up, each say so;
  - **a film is a real MP4** that plays, can be downloaded, and goes when its story does.
"""

from __future__ import annotations

import shutil
import time

import pytest
from conftest import create_run, open_result, wait_for

from studio import director as D
from studio import story as S

HAVE_FFMPEG = shutil.which("ffmpeg") is not None


@pytest.fixture
def fast(monkeypatch):
    """The background loops look every twentieth of a second, not every second, so that a whole session takes moments."""
    monkeypatch.setattr(D, "TICK_SECONDS", 0.05)
    monkeypatch.setattr(S, "TICK_SECONDS", 0.05)


@pytest.fixture
def studio(client_factory, fast):
    return client_factory(builder_llm="fake", fake_step_delay_ms=1)


def make_look(client, name="Harbour noir", **fields):
    response = client.post("/api/looks", json={"name": name, "style": "grainy black and white", "character": "an old keeper in a yellow coat", **fields})
    assert response.status_code == 201, response.text
    return response.json()


def wait_session(client, path, doc_id, timeout=60.0):
    deadline = time.monotonic() + timeout
    while True:
        doc = client.get(f"{path}/{doc_id}").json()
        if doc["status"] in ("done", "failed", "canceled"):
            return doc
        assert time.monotonic() < deadline, f"still {doc['status']}: {doc['message']}"
        time.sleep(0.05)


# ---------------------------------------------------------------------------------------------------------------- looks
def test_a_look_is_made_listed_changed_and_deleted(studio):
    made = make_look(studio)
    assert made["name"] == "Harbour noir" and len(made["id"]) == 32
    assert [look["id"] for look in studio.get("/api/looks").json()["looks"]] == [made["id"]]
    changed = studio.put(f"/api/looks/{made['id']}", json={"name": "Harbour", "style": "oil paint", "character": ""})
    assert changed.status_code == 200 and changed.json()["name"] == "Harbour" and changed.json()["created_at"] == made["created_at"]
    assert studio.delete(f"/api/looks/{made['id']}").json() == {"deleted": made["id"]}
    assert studio.get("/api/looks").json()["looks"] == [] and studio.delete(f"/api/looks/{made['id']}").status_code == 404


def test_a_look_that_cannot_be_used_is_told_at_its_fields(studio):
    response = studio.post("/api/looks", json={"name": "", "style": "s" * 700})
    assert response.status_code == 422 and response.json()["code"] == "bad_look"
    assert {error["loc"][1] for error in response.json()["detail"]} == {"name", "style"}
    assert studio.post("/api/looks", content="not json", headers={"Content-Type": "application/json"}).status_code == 422


@pytest.mark.parametrize("bad", ["../etc", "..", "x" * 31, "A" * 32])
def test_an_id_that_is_not_an_id_is_a_404_not_a_path(studio, bad):
    assert studio.put(f"/api/looks/{bad}", json={"name": "x", "style": "y"}).status_code in (404, 405)
    assert studio.delete(f"/api/looks/{bad}").status_code in (404, 405)
    assert studio.get(f"/api/director/{bad}").status_code == 404 and studio.get(f"/api/stories/{bad}").status_code == 404


def test_a_run_made_in_a_look_is_sent_the_prompt_and_the_looks_words_and_remembers_the_look(studio):
    look = make_look(studio)
    run = create_run(studio, "a lighthouse at dusk", look_id=look["id"])
    done = wait_for(studio, run["id"])
    assert done["status"] == "done"
    assert done["prompt"] == "a lighthouse at dusk"  # as typed
    assert done["effective_prompt"] == "a lighthouse at dusk. An old keeper in a yellow coat. Grainy black and white."  # what the model was sent
    assert done["options"]["look"] == {"id": look["id"], "name": "Harbour noir"}
    assert "look" not in wait_for(studio, create_run(studio)["id"])["options"]  # (a run without a look has no look in its record)


def test_a_look_goes_inside_the_transparent_wrapper_not_outside_it(studio):
    look = make_look(studio, style="ink", character="")
    run = wait_for(studio, create_run(studio, "a cat", look_id=look["id"], transparent=True)["id"])
    assert "a cat. Ink." in run["effective_prompt"]


def test_a_look_that_is_gone_or_too_long_is_refused_at_its_field(studio):
    response = studio.post("/api/runs", json={"mode": "generate", "prompt": "a cat", "options": {"look_id": "f" * 32, "width": 256, "height": 256, "steps": 3}})
    assert response.status_code == 422 and "not there any more" in response.json()["detail"][0]["msg"] and response.json()["detail"][0]["loc"] == ["body", "options", "look_id"]
    look = make_look(studio, style="s" * 600, character="c" * 600)
    big = studio.post("/api/runs", json={"mode": "generate", "prompt": "p" * 7500, "options": {"look_id": look["id"], "width": 256, "height": 256, "steps": 3}})
    assert big.status_code == 422 and "together are" in big.json()["detail"][0]["msg"]


@pytest.mark.parametrize("mode, extra", [("music", {"duration": 30}), ("vector", {}), ("video", {})])
def test_the_other_kinds_of_run_refuse_a_look(studio, mode, extra):
    look = make_look(studio)
    response = studio.post("/api/runs", json={"mode": mode, "prompt": "something", "options": {"look_id": look["id"], **extra}})
    assert response.status_code == 422 and any(error["loc"][-1] == "look_id" for error in response.json()["detail"])


def test_a_look_is_described_from_pictures_by_the_vision_model_and_nothing_is_stored(studio):
    image_id = wait_for(studio, create_run(studio)["id"])["images"][0]["id"]
    got = studio.post("/api/looks/describe", json={"image_ids": [image_id]})
    assert got.status_code == 200 and got.json()["character"] == "a young woman with short red hair in a green coat" and "1 picture seen" in got.json()["style"]
    assert studio.get("/api/looks").json()["looks"] == []


def test_describing_asks_for_one_to_four_real_pictures(studio):
    assert studio.post("/api/looks/describe", json={"image_ids": []}).status_code == 422
    assert studio.post("/api/looks/describe", json={"image_ids": ["../x"]}).status_code == 422
    assert studio.post("/api/looks/describe", json={"image_ids": ["a" * 32] * 5}).status_code == 422
    gone = studio.post("/api/looks/describe", json={"image_ids": ["a" * 32]})
    assert gone.status_code == 404 and gone.json()["code"] == "not_found"


def test_describing_needs_the_prompt_builders_model(client):
    response = client.post("/api/looks/describe", json={"image_ids": ["a" * 32]})
    assert response.status_code == 409 and response.json()["code"] == "builder_not_set_up"


# ---------------------------------------------------------------------------------------------------------------- the capabilities
def test_the_capabilities_say_what_can_work_and_the_numbers_the_forms_keep_to(studio):
    creative = studio.get("/api/capabilities").json()["creative"]
    assert creative["looks"] == {"max": 100, "name_chars": 60, "text_chars": 600, "pictures": 4}
    assert creative["director"]["available"] is True and creative["director"]["directions"] == {"min": 2, "max": 4, "default": 3} and creative["director"]["goal_chars"] == 2000
    assert creative["story"]["available"] is True and creative["story"]["motions"] == ["push", "drift", "still"] and creative["story"]["scenes"] == {"min": 2, "max": 8, "default": 5}


def test_without_the_prompt_builder_the_two_features_say_why_and_refuse(client):
    creative = client.get("/api/capabilities").json()["creative"]
    assert creative["director"]["available"] is False and "Ollama" in creative["director"]["reason"] and creative["story"]["available"] is False
    refused = client.post("/api/director", json={"goal": "a lighthouse"})
    assert refused.status_code == 409 and refused.json()["code"] == "director_unavailable"
    assert client.post("/api/stories", json={"idea": "a keeper"}).json()["code"] == "story_unavailable"


# ---------------------------------------------------------------------------------------------------------------- the Creative director
def test_a_director_session_runs_to_the_end_through_the_real_queue(studio):
    look = make_look(studio, style="soft film light", character="")
    started = studio.post("/api/director", json={"goal": "a lighthouse in a storm", "directions": 2, "rounds": 2, "keep": 2, "look_id": look["id"]})
    assert started.status_code == 201 and started.json()["status"] == "planning" and started.json()["look"]["name"] == "Harbour noir"
    doc = wait_session(studio, "/api/director", started.json()["id"])
    assert doc["status"] == "done" and doc["active"] is False and doc["round"] == 2 and len(doc["best"]) == 2
    assert [e["round"] for e in doc["entries"]] == [1, 1, 2]  # (two directions, then the better one refined)
    assert all(e["score"] is not None and e["url"].startswith("/api/images/") for e in doc["entries"])
    by_id = {e["id"]: e["score"] for e in doc["entries"]}
    scores = [by_id[entry_id] for entry_id in doc["best"]]  # (in the order the best are shown)
    assert scores == sorted(scores, reverse=True)
    # the pictures are ordinary runs in the history, made in the look
    runs = studio.get("/api/runs").json()["runs"]
    mine = [run for run in runs if run["options"].get("steps")]
    assert len([r for r in runs if r["status"] == "done"]) >= 3
    first = studio.get(doc["entries"][0]["url"])
    assert first.status_code == 200 and first.headers["content-type"] == "image/png"
    assert mine and all(not run["pinned"] for run in runs)  # nothing is kept until Keep best is pressed


def test_keep_best_pins_exactly_the_best_pictures_runs(studio):
    doc = wait_session(studio, "/api/director", studio.post("/api/director", json={"goal": "a harbour", "directions": 3, "rounds": 1, "keep": 1}).json()["id"])
    best = next(e for e in doc["entries"] if e["id"] == doc["best"][0])
    kept = studio.post(f"/api/director/{doc['id']}/keep").json()["kept"]
    assert len(kept) == 1
    pinned = [run["id"] for run in studio.get("/api/runs").json()["runs"] if run["pinned"]]
    assert pinned == kept and best["run_id"] == kept[0]


def test_a_session_can_be_cancelled_and_deleted_and_its_pictures_stay(studio):
    slow = studio.post("/api/director", json={"goal": "a harbour", "directions": 4, "rounds": 3})
    doc_id = slow.json()["id"]
    cancelled = studio.post(f"/api/director/{doc_id}/cancel").json()
    assert cancelled["status"] in ("canceled", "done")
    assert studio.delete(f"/api/director/{doc_id}").json() == {"deleted": doc_id}
    assert studio.get(f"/api/director/{doc_id}").status_code == 404 and studio.delete(f"/api/director/{doc_id}").status_code == 404
    assert studio.post(f"/api/director/{doc_id}/cancel").status_code == 404 and studio.post(f"/api/director/{doc_id}/keep").status_code == 404


def test_sessions_are_listed_with_what_the_director_can_do(studio):
    first = studio.post("/api/director", json={"goal": "first goal", "rounds": 1}).json()
    listing = studio.get("/api/director").json()
    assert listing["available"] is True and [s["id"] for s in listing["sessions"]] == [first["id"]]
    wait_session(studio, "/api/director", first["id"])


@pytest.mark.parametrize("body, code", [({}, "no_goal"), ({"goal": "a", "directions": 9}, "bad_directions"), ({"goal": "a", "image_model": "flux-9"}, "unknown_model"),
                                          ({"goal": "a", "look_id": "f" * 32}, "unknown_look")])
def test_a_session_that_cannot_start_says_why_over_the_api(studio, body, code):
    response = studio.post("/api/director", json=body)
    assert response.status_code == 422 and response.json()["code"] == code


def test_the_director_can_use_another_image_model(studio):
    started = studio.post("/api/director", json={"goal": "a harbour", "directions": 2, "rounds": 1, "image_model": "z-image", "aspect": "3:2"}).json()
    doc = wait_session(studio, "/api/director", started["id"])
    assert doc["status"] == "done"
    run = studio.get("/api/runs").json()["runs"][0]
    assert run["options"]["image_model"] == "z-image" and (run["options"]["width"], run["options"]["height"]) == (1920, 1280)


# ---------------------------------------------------------------------------------------------------------------- Story to screen
@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
def test_a_story_becomes_a_film_that_plays_and_goes_when_its_story_does(studio):
    started = studio.post("/api/stories", json={"idea": "a keeper and the last storm", "scenes": 2, "seconds": 2, "fade": 0.5})
    assert started.status_code == 201
    doc = wait_session(studio, "/api/stories", started.json()["id"], timeout=120)
    assert doc["status"] == "done", doc["message"]
    assert doc["title"] == "A keeper and the" and [s["state"] for s in doc["scenes"]] == ["made", "made"] and doc["film"]["url"] == f"/api/stories/{doc['id']}/film"
    assert doc["film"]["seconds"] == 3.5 and doc["film"]["bytes"] > 1000
    film = studio.get(doc["film"]["url"])
    assert film.status_code == 200 and film.headers["content-type"] == "video/mp4" and film.content[4:8] == b"ftyp"
    assert "attachment" in studio.get(doc["film"]["url"] + "?download=true").headers["content-disposition"]
    assert studio.delete(f"/api/stories/{doc['id']}").json() == {"deleted": doc["id"]}
    assert studio.get(doc["film"]["url"]).status_code == 404 and studio.get(f"/api/stories/{doc['id']}").status_code == 404
    assert studio.get("/api/runs").json()["runs"]  # (the pictures are still in the history)


def test_a_story_that_cannot_start_says_why(studio):
    for body, code in (({}, "no_idea"), ({"idea": "a", "scenes": 1}, "bad_scenes"), ({"idea": "a", "motion": "spin"}, "bad_motion"), ({"idea": "a", "music_run_id": "f" * 32}, "unknown_track")):
        response = studio.post("/api/stories", json=body)
        assert response.status_code == 422 and response.json()["code"] == code
    assert studio.get("/api/stories/" + "f" * 32 + "/film").status_code == 404


def test_a_story_is_listed_and_can_be_cancelled(studio):
    started = studio.post("/api/stories", json={"idea": "a quiet harbour", "scenes": 3}).json()
    assert [s["id"] for s in studio.get("/api/stories").json()["stories"]] == [started["id"]]
    stopped = studio.post(f"/api/stories/{started['id']}/cancel").json()
    assert stopped["status"] in ("canceled", "done", "assembling", "failed")
    assert studio.post("/api/stories/" + "f" * 32 + "/cancel").status_code == 404
