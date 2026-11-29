"""Queue smarts on the server (DESIGN.md §47, criteria 501 to 512): how long jobs take and when the line is done, Pause and Resume, Run next, and putting jobs that need the same model together.

The real app with the fake pipeline, in the style of `test_queue_reorder.py`. What these protect, in a person's terms:
  - **Pause really pauses**: the job that is going finishes, nothing new starts, jobs can still be added, moved and canceled, Resume carries on from the front, and a restart does not
    forget that the queue was paused (a studio that starts up working when it was told to hold would take the GPU from whatever you paused it for);
  - **Run next puts a job first and nothing else** and refuses what cannot be moved, in the words the other moves use;
  - **grouping is one step that can be taken back**, never makes a queue worse, and the way back refuses a queue that has changed;
  - **the times are the machine's own**: a job's estimate is what the same kind of job took HERE, and a job nothing is known of has none.
"""

from __future__ import annotations

import time

import pytest
from conftest import close, create_run, wait_for
from test_m2 import wait_status
from video_support import accept_licence, create_clip, record_events, wait_for_video_probe


RUNNING = frozenset({"running"})
DONE = frozenset({"done"})


def hold(client, steps: int = 40) -> dict:
    """A run that keeps the worker busy (40 steps at 25 ms: about a second), so that what is made after it waits."""
    running = create_run(client, "going now", steps=steps)
    wait_for(client, running["id"], RUNNING)
    return running


def music(client, words: str = "a slow tune", duration: int = 10) -> dict:
    response = client.post("/api/runs", json={"mode": "music", "prompt": words, "options": {"duration": duration}})
    assert response.status_code == 201, response.text
    return response.json()


def queue(client) -> dict:
    return client.get("/api/queue").json()


def waiting(client) -> list[str]:
    return [item["id"] for item in queue(client)["queued"]]


def post(client, path: str, **body):
    return client.post(f"/api/queue/{path}", json=body) if body else client.post(f"/api/queue/{path}")


def set_took(client, run_id: str, seconds: float) -> None:
    """Say a finished run took `seconds` (the fake pipeline finishes in a moment: the estimates are tested against times that are not)."""
    with client.app.state.jobs.db.tx() as c:
        c.execute("UPDATE runs SET started_at=?, finished_at=? WHERE id=?",
                  ("2026-11-01T10:00:00.000Z", f"2026-11-01T10:{int(seconds // 60):02d}:{int(seconds % 60):02d}.000Z", run_id))


def seed_pictures(client, took: float, count: int = 3, **options) -> None:
    for n in range(count):
        done = wait_for(client, create_run(client, f"history {n}", **{"steps": 3, **options})["id"])
        assert done["status"] == "done"
        set_took(client, done["id"], took)


# ---------------------------------------------------------------- Pause and Resume (criteria 503 to 505)
def test_pause_lets_the_job_going_finish_and_starts_nothing_new_and_resume_carries_on_from_the_front(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    running = hold(client)
    a, b = create_run(client, "first waiting"), create_run(client, "second waiting")
    answer = post(client, "pause")
    assert answer.status_code == 200 and answer.json()["paused"] is True and answer.json()["running"]["id"] == running["id"]
    assert wait_for(client, running["id"])["status"] == "done"  # the job that was going was not stopped
    time.sleep(0.8)  # long enough for the worker to have taken a job, had it been going to
    assert queue(client)["running"] is None and queue(client)["paused"] is True
    assert [client.get(f"/api/runs/{r['id']}").json()["status"] for r in (a, b)] == ["queued", "queued"]
    assert waiting(client) == [a["id"], b["id"]]
    assert client.get("/api/status").json()["queue"]["paused"] is True

    answer = post(client, "resume")
    assert answer.json()["paused"] is False
    first, second = wait_for(client, a["id"]), wait_for(client, b["id"])
    assert first["status"] == second["status"] == "done" and first["finished_at"] <= second["started_at"]  # in the order they waited in
    assert client.get("/api/status").json()["queue"]["paused"] is False


def test_a_paused_queue_is_idle_so_the_loaded_model_is_given_back_after_the_idle_wait_and_the_waiting_job_stays_waiting(client_factory):
    """Pause is for letting something else (Hermes, on the same GPU) have the memory: with a job waiting that is not allowed to start, the worker must still count as idle, or the model
    would sit in memory for as long as the queue is held. (It is also what stops the loop from spinning: a paused queue has a waiting job and nothing to take.)"""
    client = client_factory(fake_step_delay_ms=25, idle_timeout_min=0.03)  # about 2 s
    running = hold(client)
    waiting_job = create_run(client, "stays waiting")
    post(client, "pause")
    assert wait_for(client, running["id"])["status"] == "done"
    wait_status(client, lambda s: s["worker"]["state"] == "unloaded", timeout=20)  # the model was unloaded after the idle wait, with a job waiting
    assert client.get(f"/api/runs/{waiting_job['id']}").json()["status"] == "queued"
    post(client, "resume")  # and a resume loads it again for the job that was waiting
    assert wait_for(client, waiting_job["id"])["status"] == "done"


def test_while_paused_jobs_can_still_be_added_moved_and_canceled(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    post(client, "pause")
    a, b = create_run(client, "a"), create_run(client, "b")
    c = create_run(client, "c")  # a job is accepted, and waits
    assert waiting(client) == [a["id"], b["id"], c["id"]]
    assert post(client, "run-next", id=c["id"]).status_code == 200 and waiting(client) == [c["id"], a["id"], b["id"]]
    assert client.post("/api/queue/move", json={"id": a["id"], "after": b["id"]}).status_code == 200 and waiting(client) == [c["id"], b["id"], a["id"]]
    assert client.post(f"/api/runs/{b['id']}/cancel").status_code in (200, 202)
    assert waiting(client) == [c["id"], a["id"]]
    time.sleep(0.4)
    assert client.get(f"/api/runs/{c['id']}").json()["status"] == "queued"  # still nothing started
    post(client, "resume")
    assert wait_for(client, c["id"])["status"] == "done" and wait_for(client, a["id"])["status"] == "done"


def test_pausing_twice_or_resuming_when_not_paused_changes_nothing_and_is_not_an_error(client_factory):
    client = client_factory()
    assert post(client, "resume").json()["paused"] is False
    assert post(client, "pause").json()["paused"] is True and post(client, "pause").json()["paused"] is True
    assert post(client, "resume").json()["paused"] is False and post(client, "resume").json()["paused"] is False


def test_every_open_page_is_told_when_the_queue_is_paused_and_when_it_is_resumed(client_factory):
    client = client_factory()
    seen = record_events(client)
    post(client, "pause")
    post(client, "pause")  # already paused: nothing to tell
    post(client, "resume")
    told = [data["paused"] for event, data in seen if event == "queue.updated"]
    assert told == [True, False]


def test_a_restart_does_not_forget_that_the_queue_was_paused(client_factory):
    client = client_factory()
    post(client, "pause")
    close(client)  # the server stops
    again = client_factory()  # and starts again, on the same data
    assert queue(again)["paused"] is True and again.get("/api/status").json()["queue"]["paused"] is True
    waiting_run = create_run(again, "waits after the restart")
    time.sleep(0.5)
    assert again.get(f"/api/runs/{waiting_run['id']}").json()["status"] == "queued"
    post(again, "resume")
    assert wait_for(again, waiting_run["id"])["status"] == "done"
    close(again)
    third = client_factory()
    assert queue(third)["paused"] is False  # and a resume is remembered as well


# ---------------------------------------------------------------- Run next (criterion 506)
def test_run_next_puts_a_waiting_job_before_every_other_waiting_job_and_does_not_stop_the_one_going(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    running = hold(client, 60)
    a, b, c = create_run(client, "a"), create_run(client, "b"), create_run(client, "c")
    answer = post(client, "run-next", id=c["id"])
    assert answer.status_code == 200 and [item["id"] for item in answer.json()["queued"]] == [c["id"], a["id"], b["id"]]
    assert answer.json()["running"]["id"] == running["id"]
    assert post(client, "run-next", id=c["id"]).status_code == 200 and waiting(client) == [c["id"], a["id"], b["id"]]  # first already: left as it is
    assert wait_for(client, c["id"])["status"] == "done"
    assert wait_for(client, a["id"])["started_at"] >= wait_for(client, c["id"])["finished_at"]  # c was made before a


def test_run_next_puts_a_job_before_one_that_has_started_too(client_factory):
    """A reading that has made a part and waits for its next turn is locked, as a move says; other jobs can still be put before it."""
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 60)
    a, b = create_run(client, "a"), create_run(client, "b")
    with client.app.state.jobs.db.tx() as c:  # a has started once (as a reading's part would have)
        c.execute("UPDATE runs SET started_at='2026-11-01T10:00:00.000Z' WHERE id=?", (a["id"],))
    assert post(client, "run-next", id=b["id"]).status_code == 200 and waiting(client) == [b["id"], a["id"]]
    refusal = post(client, "run-next", id=a["id"])  # but the one that has started cannot be moved
    assert refusal.status_code == 409 and refusal.json()["code"] == "not_movable"


def test_run_next_refuses_what_cannot_be_moved_in_the_words_the_other_moves_use(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    running = hold(client, 60)
    refused = post(client, "run-next", id=running["id"])
    assert refused.status_code == 409 and refused.json()["code"] == "not_movable"
    assert post(client, "run-next", id="0" * 32).status_code == 404 and post(client, "run-next", id="not-an-id").status_code == 404
    assert post(client, "run-next", ids=["x"]).status_code == 422  # a request that says something else
    done = create_run(client, "will be done")
    wait_for(client, done["id"])
    assert post(client, "run-next", id=done["id"]).json()["code"] == "not_movable"


# ---------------------------------------------------------------- grouping by model (criteria 507 to 509)
def test_grouping_puts_the_jobs_that_need_the_loaded_model_first_and_the_way_back_restores_the_order(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 80)  # the image model is in use
    m1, i2, m3, i4 = music(client, "tune one"), create_run(client, "picture two"), music(client, "tune three"), create_run(client, "picture four")
    before = queue(client)
    assert [item["model_change"] for item in before["queued"]] == [True, True, True, True] and before["model_changes"] == 4

    answer = post(client, "group")
    body = answer.json()
    assert answer.status_code == 200 and [item["id"] for item in body["queued"]] == [i2["id"], i4["id"], m1["id"], m3["id"]]
    assert body["grouped"] == {"changed": True, "before": 4, "after": 1, "previous_order": [m1["id"], i2["id"], m3["id"], i4["id"]]}
    assert [item["model_change"] for item in body["queued"]] == [False, False, True, False] and body["model_changes"] == 1

    again = post(client, "group").json()  # a queue that is grouped is left alone
    assert again["grouped"]["changed"] is False and again["grouped"]["before"] == again["grouped"]["after"] == 1
    assert [item["id"] for item in again["queued"]] == [i2["id"], i4["id"], m1["id"], m3["id"]]

    undone = post(client, "order", ids=body["grouped"]["previous_order"])
    assert undone.status_code == 200 and [item["id"] for item in undone.json()["queued"]] == [m1["id"], i2["id"], m3["id"], i4["id"]]


def test_grouping_on_an_empty_or_one_job_queue_does_nothing(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    assert post(client, "group").json()["grouped"] == {"changed": False, "before": 0, "after": 0, "previous_order": []}
    hold(client, 60)
    only = create_run(client, "alone")
    assert post(client, "group").json()["grouped"]["changed"] is False and waiting(client) == [only["id"]]


def test_grouping_tells_every_open_page_and_is_not_told_when_nothing_changed(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 80)
    music(client), create_run(client, "p"), music(client, "two")
    seen = record_events(client)
    post(client, "group")
    post(client, "group")
    assert len([1 for event, _ in seen if event == "queue.updated"]) == 1


# ---------------------------------------------------------------- the exact order (criterion 509)
def test_the_exact_order_is_set_only_for_exactly_the_jobs_that_are_waiting(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 80)
    a, b, c = create_run(client, "a"), create_run(client, "b"), create_run(client, "c")
    assert post(client, "order", ids=[c["id"], b["id"], a["id"]]).status_code == 200 and waiting(client) == [c["id"], b["id"], a["id"]]
    same = post(client, "order", ids=[c["id"], b["id"], a["id"]])  # already so: nothing changes
    assert same.status_code == 200 and waiting(client) == [c["id"], b["id"], a["id"]]
    for ids in ([a["id"], b["id"]], [a["id"], b["id"], c["id"], "f" * 32], [a["id"], a["id"], b["id"]], []):  # a job missing, an extra one, one twice, none
        refused = post(client, "order", ids=ids)
        assert refused.status_code == 409 and refused.json()["code"] == "queue_changed"
    assert waiting(client) == [c["id"], b["id"], a["id"]]  # nothing was done by any of them
    assert post(client, "order", ids=["nonsense"]).status_code == 422


def test_a_job_that_has_started_keeps_its_place_in_every_way_of_moving_it(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 80)
    a, b, c = create_run(client, "a"), create_run(client, "b"), create_run(client, "c")
    with client.app.state.jobs.db.tx() as conn:
        conn.execute("UPDATE runs SET started_at='2026-11-01T10:00:00.000Z' WHERE id=?", (b["id"],))
    refused = post(client, "order", ids=[b["id"], a["id"], c["id"]])
    assert refused.status_code == 409 and refused.json()["code"] == "not_movable"
    assert post(client, "order", ids=[c["id"], b["id"], a["id"]]).status_code == 200  # b stays second while the others change places
    assert waiting(client) == [c["id"], b["id"], a["id"]]
    grouped = post(client, "group").json()
    assert waiting(client)[1] == b["id"] and grouped["grouped"]["after"] <= grouped["grouped"]["before"]


# ---------------------------------------------------------------- the times (criteria 501, 502)
def test_a_job_has_no_time_until_the_same_kind_of_job_has_been_made_here(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 60)
    create_run(client, "a"), create_run(client, "b")
    listing = queue(client)
    assert listing["running"]["estimate_s"] is None and listing["running"]["remaining_s"] is None
    assert [(item["estimate_s"], item["eta_s"]) for item in listing["queued"]] == [(None, None), (None, None)] and listing["total_s"] is None


def test_the_listing_tells_how_long_each_job_will_take_and_when_each_will_be_done(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    seed_pictures(client, took=90.0)  # a picture of 3 steps at 256x256 took 90 s, three times
    hold(client, 30)  # 30 steps: ten times the work of a 3-step picture
    a, b = create_run(client, "double", steps=6), create_run(client, "single", steps=3)
    listing = queue(client)
    assert listing["running"]["estimate_s"] == pytest.approx(900.0)
    remaining = listing["running"]["remaining_s"]
    assert 880.0 < remaining <= 900.0 and listing["running"]["elapsed_s"] == pytest.approx(900.0 - remaining, abs=0.2)
    first, second = listing["queued"]
    assert (first["id"], first["estimate_s"], second["id"], second["estimate_s"]) == (a["id"], pytest.approx(180.0), b["id"], pytest.approx(90.0))
    assert first["eta_s"] == pytest.approx(remaining + 180.0, abs=0.2) and second["eta_s"] == pytest.approx(remaining + 270.0, abs=0.2)
    assert listing["total_s"] == pytest.approx(remaining + 270.0, abs=0.2) and listing["model_changes"] == 0


def test_a_track_is_worked_out_from_how_long_a_second_of_music_took(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    done = wait_for(client, music(client, "history", duration=10)["id"])
    set_took(client, done["id"], 30.0)  # 3 s of work for each second of music
    hold(client, 60)
    longer = music(client, "longer", duration=20)
    assert queue(client)["queued"][0]["id"] == longer["id"] and queue(client)["queued"][0]["estimate_s"] == pytest.approx(60.0)


def test_one_job_with_no_estimate_makes_every_time_after_it_unknown(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    seed_pictures(client, took=60.0)
    hold(client, 60)  # the job going is a picture of the kind that has history, so it has a time
    known = create_run(client, "known", steps=3)
    unknown = music(client, "no music was ever made here")
    last = create_run(client, "after the unknown", steps=3)
    queued = {item["id"]: item for item in queue(client)["queued"]}
    assert queued[known["id"]]["eta_s"] is not None
    assert queued[unknown["id"]]["estimate_s"] is None and queued[unknown["id"]]["eta_s"] is None
    assert queued[last["id"]]["estimate_s"] is not None and queued[last["id"]]["eta_s"] is None  # it has a time of its own, but no one can say when it starts


def test_a_waiting_clip_has_a_time_from_the_video_engines_own_rule(client_factory):
    client = client_factory(quiet=True, fake_step_delay_ms=25)
    wait_for_video_probe(client)
    accept_licence(client)
    hold(client, 60)
    clip = create_clip(client, "a clip", seconds=5, width=512, height=320)
    item = queue(client)["queued"][0]
    assert item["id"] == clip["id"] and item["kind"] == "video" and item["estimate_s"] is not None and item["estimate_s"] > 0
    table = client.get("/api/capabilities").json()["limits"]["video"]["estimate"]
    from studio.video.estimate import estimate_clip

    assert item["estimate_s"] == pytest.approx(estimate_clip(table, 5, 512, 320, 24)[0], abs=0.1)  # the very number the Video tab's own card works out


def test_a_waiting_hd_clip_is_counted_at_the_size_the_program_makes_not_the_size_that_is_kept(client_factory):
    """HD 1920x1080 is made at 1920x1088 and trimmed (DESIGN.md §46.20): the work is the made size's, in the queue as on the clip's own card. A 30 s clip, so that the 0.7% shows in a time
    that is rounded to a tenth of a second."""
    from studio.video.estimate import estimate_clip

    client = client_factory(quiet=True, fake_step_delay_ms=25)
    wait_for_video_probe(client)
    accept_licence(client)
    hold(client, 60)
    create_clip(client, "an hd clip", seconds=30, width=1920, height=1080)
    table = client.get("/api/capabilities").json()["limits"]["video"]["estimate"]
    made, kept = round(estimate_clip(table, 30, 1920, 1088)[0], 1), round(estimate_clip(table, 30, 1920, 1080)[0], 1)
    assert made != kept  # the test means something only if the two sizes read differently
    assert queue(client)["queued"][0]["estimate_s"] == made


def test_a_hidden_job_such_as_a_voice_sample_has_no_time(client_factory):
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 60)
    waiting_run = create_run(client, "a picture")
    with client.app.state.jobs.db.tx() as conn:
        conn.execute("UPDATE runs SET hidden=1 WHERE id=?", (waiting_run["id"],))
    assert queue(client)["queued"][0]["estimate_s"] is None


def test_the_listing_asks_nothing_of_the_video_engine_when_no_clip_is_waiting(client_factory, monkeypatch):
    client = client_factory(fake_step_delay_ms=25)
    hold(client, 60)
    create_run(client, "a picture")
    calls = []
    monkeypatch.setattr("studio.jobs.video_limits", lambda *a, **k: calls.append(1) or {"estimate": {}})
    queue(client)
    assert calls == []


def test_the_queue_cap_still_counts_while_the_queue_is_paused(client_factory):
    """A paused queue takes jobs, but not more than it is allowed to hold: pausing is not a way round the cap."""
    client = client_factory(queue_cap=2, fake_step_delay_ms=25)
    post(client, "pause")
    create_run(client, "one"), create_run(client, "two")
    refused = client.post("/api/runs", json={"mode": "generate", "prompt": "three", "options": {"width": 256, "height": 256, "steps": 3}})
    assert refused.status_code == 429 and queue(client)["cap"] == 2 and len(waiting(client)) == 2
