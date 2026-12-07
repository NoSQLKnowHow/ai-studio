"""The seeds of a run's pictures (DESIGN.md section 57, criteria 652 to 657).

Asked for four pictures at seed 123, the studio used to make 123, 124, 125 and 126: neighbours, and a run at seed 124 then shared three of its pictures with the first. Now the first
picture keeps the seed asked for and the others are far from it and from each other (`studio/seeds.py`). These tests protect:

* the rule itself: the first picture is the base seed, the others are far apart and different, the whole set is the same every time and the first few do not change when more are asked
  for, seeds one apart share nothing, and every value is a real seed;
* the exact values for a few bases (**pinned**): a recorded run is reproduced by Retry and Regenerate larger from its base seed and the rule alone, so a change of the mixing would quietly
  make every such repeat a different set of pictures. If one of these fails because the mixing was changed on purpose, that change needs a NEW rule recorded under a new name, not an edit;
* what the server does with it: the pictures of a new run have these seeds, the run says so (`seed_spread`), a run that is asked to repeat an older one exactly (`seed_spread: false`)
  and a run stored before the rule existed (no record) keep `seed`, `seed + 1`, ..., and the other kinds of run (music, vector, video) neither accept the option nor change.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from conftest import create_edit, create_run, image_bytes, stage, wait_for

from studio import seeds as S

SEED_MAX = 2**32 - 1


def gaps(seeds: list[int]) -> list[int]:
    """The distance between every two seeds of a list."""
    return [abs(a - b) for i, a in enumerate(seeds) for b in seeds[i + 1:]]


# ------------------------------------------------------------------------------------------------------------------------ the rule
def test_the_exact_seeds_of_a_few_bases_never_change():
    """Pinned. Retry and Regenerate larger repeat a recorded run from its base seed and this rule, so these values are part of every such run's recipe."""
    assert S.spread_seeds(123, 4) == [123, 4151382141, 1432947684, 52196772]
    assert S.spread_seeds(124, 4) == [124, 2693780487, 682096166, 2633181887]
    assert S.spread_seeds(123, 8)[4:] == [549469027, 432844121, 3376677097, 4170551480]  # (the first four are those above: asking for more keeps them)
    assert S.spread_seeds(0, 3) == [0, 301794027, 3140136926]  # the two ends of the range are pinned too
    assert S.spread_seeds(SEED_MAX, 3) == [SEED_MAX, 2980047484, 801707359]
    assert S.spread_seeds(SEED_MAX, 1) == [SEED_MAX]


def test_the_first_picture_keeps_the_seed_that_was_asked_for():
    for base in (0, 1, 123, 99999, SEED_MAX - 1, SEED_MAX):
        for count in (1, 2, 8, 64):
            assert S.spread_seeds(base, count)[0] == base
    assert S.spread_seeds(123, 1) == [123]  # one picture is exactly what it always was


def test_the_seeds_of_a_batch_are_far_apart_different_and_real_seeds():
    """The point of the change: no two pictures of a run are neighbours, from the smallest base seeds to the largest, with as many pictures as a run may ask for (64)."""
    for base in (0, 1, 2, 123, 4096, 99999, 2**31, SEED_MAX - 1, SEED_MAX):
        for count in (2, 4, 8, 16, 64):
            seeds = S.spread_seeds(base, count)
            assert len(seeds) == count and len(set(seeds)) == count
            assert all(0 <= seed <= SEED_MAX for seed in seeds)
            assert min(gaps(seeds)) >= S.MIN_GAP, (base, count)


def test_the_distance_holds_for_many_bases_not_only_the_chosen_ones():
    smallest = min(min(gaps(S.spread_seeds(base, 8))) for base in range(0, 6000, 7))
    assert smallest >= S.MIN_GAP
    assert S.MIN_GAP >= 4_000_000  # about a thousandth of the range: seeds that differ in their first digits, not their last


def test_the_same_base_and_place_always_give_the_same_seed():
    assert S.spread_seeds(555, 8) == S.spread_seeds(555, 8)


def test_asking_for_more_pictures_keeps_the_seeds_of_the_first_ones():
    """A person who likes picture 2 of 4 and asks for 8 must find the same four first."""
    for base in (0, 123, 99999, SEED_MAX):
        eight = S.spread_seeds(base, 8)
        for count in (1, 2, 3, 4, 7):
            assert S.spread_seeds(base, count) == eight[:count]


def test_seeds_that_are_one_apart_have_nothing_in_common():
    """The reason for the mixing: with the old rule seed 123 and seed 124 made three of four pictures the same. Now their sets are unrelated, and not the same set moved by one."""
    for base in range(0, 300):
        a, b = S.spread_seeds(base, 8), S.spread_seeds(base + 1, 8)
        assert not set(a) & set(b)
        assert all(abs(x - y) > 1000 for x, y in zip(a[1:], b[1:])), base  # not even a little moved


def test_the_old_rule_is_still_there_for_older_runs_and_for_music_and_vector():
    assert S.sequential_seeds(123, 4) == [123, 124, 125, 126]
    assert S.seeds_for(123, 4, spread=False) == [123, 124, 125, 126]
    assert S.seeds_for(123, 4, spread=True) == S.spread_seeds(123, 4)


def test_a_seed_that_is_not_one_and_a_run_without_pictures_are_refused():
    for base in (-1, SEED_MAX + 1):
        with pytest.raises(ValueError, match="between 0 and"):
            S.spread_seeds(base, 2)
    with pytest.raises(ValueError, match="at least one picture"):
        S.spread_seeds(5, 0)


def test_the_search_for_a_far_seed_always_ends(monkeypatch):
    """With a distance that cannot be had (more than the range allows) the draws run out and the seeds are still different, the same every time, and real: the loop is never endless."""
    monkeypatch.setattr(S, "MIN_GAP", 2**31)
    seeds = S.spread_seeds(123, 6)
    assert len(set(seeds)) == 6 and seeds[0] == 123 and all(0 <= seed <= SEED_MAX for seed in seeds)
    assert seeds == S.spread_seeds(123, 6)


# ------------------------------------------------------------------------------------------------------------------------ the server
def seeds_of(run: dict) -> list[int]:
    return [image["seed"] for image in run["images"]]


def test_a_new_run_makes_its_pictures_with_spread_seeds_and_says_so(client):
    run = create_run(client, "a lighthouse at dusk", seed=123, num_images=4)
    assert run["options"]["seed"] == 123 and run["options"]["seed_spread"] is True
    done = wait_for(client, run["id"])
    assert done["status"] == "done"
    assert seeds_of(done) == S.spread_seeds(123, 4) == [123, 4151382141, 1432947684, 52196772]  # what the card and the files carry, not 123 to 126
    assert client.get(f"/api/runs/{run['id']}").json()["options"]["seed_spread"] is True


def test_the_complaint_itself_two_runs_one_seed_apart_share_no_picture(client):
    first = wait_for(client, create_run(client, "a harbour", seed=123, num_images=4)["id"])
    second = wait_for(client, create_run(client, "a harbour", seed=124, num_images=4)["id"])
    assert not set(seeds_of(first)) & set(seeds_of(second))
    assert min(gaps(seeds_of(first))) >= S.MIN_GAP and min(gaps(seeds_of(second))) >= S.MIN_GAP


def test_a_random_seed_is_the_first_pictures_and_the_others_follow_from_it(client):
    done = wait_for(client, create_run(client, "a harbour", num_images=4)["id"])
    base = done["options"]["seed"]
    assert done["options"]["seed_was_random"] is True
    assert seeds_of(done) == S.spread_seeds(base, 4) and seeds_of(done)[0] == base


def test_a_picture_made_alone_has_the_seed_asked_for(client):
    done = wait_for(client, create_run(client, "a harbour", seed=777)["id"])
    assert seeds_of(done) == [777]


def test_an_edit_run_follows_the_same_rule(client):
    ref = stage(client, image_bytes())
    done = wait_for(client, create_edit(client, "make it blue", [{"upload_id": ref["upload_id"]}], seed=123, num_images=3)["id"])
    assert done["options"]["seed_spread"] is True and seeds_of(done) == S.spread_seeds(123, 3)


def test_asking_for_the_old_rule_gets_it_and_the_run_says_so(client):
    """What Retry and Regenerate larger send for a run that was made before the rule existed, so that the repeat is exactly the pictures it was."""
    run = create_run(client, "a harbour", seed=123, num_images=4, seed_spread=False)
    assert run["options"]["seed_spread"] is False
    done = wait_for(client, run["id"])
    assert seeds_of(done) == [123, 124, 125, 126]
    assert client.get(f"/api/runs/{run['id']}").json()["options"]["seed_spread"] is False  # and a repeat of THIS run asks for the same again


def test_asking_for_the_new_rule_is_the_same_as_not_saying(client):
    asked = wait_for(client, create_run(client, "a harbour", seed=5, num_images=3, seed_spread=True)["id"])
    unsaid = wait_for(client, create_run(client, "a harbour", seed=5, num_images=3)["id"])
    assert seeds_of(asked) == seeds_of(unsaid) == S.spread_seeds(5, 3)


def test_the_worker_is_sent_the_rule_the_run_recorded(client):
    run = create_run(client, "a harbour", seed=123, num_images=4)
    wait_for(client, run["id"])
    job = client.app.state.jobs._job_for(client.app.state.db.get_run(run["id"]))
    assert job["seeds"] == S.spread_seeds(123, 4)


def test_a_run_stored_before_the_rule_existed_keeps_its_old_seeds_even_if_it_is_still_to_be_made(client_factory, tmp_path):
    """A run made (or waiting in the queue) before the upgrade has no `seed_spread` in its stored options. It is read as the old rule: its pictures' seeds and what Retry sends do not
    move under it because the studio was updated."""
    client = client_factory(quiet=True)
    run = create_run(client, "a harbour", seed=123, num_images=4)
    wait_for(client, run["id"])
    with sqlite3.connect(tmp_path / "data" / "studio.sqlite") as db:
        stored = json.loads(db.execute("SELECT options_json FROM runs WHERE id=?", (run["id"],)).fetchone()[0])
        assert stored.pop("seed_spread") is True  # (the record an older run does not have)
        db.execute("UPDATE runs SET options_json=? WHERE id=?", (json.dumps(stored), run["id"]))
    job = client.app.state.jobs._job_for(client.app.state.db.get_run(run["id"]))
    assert job["seeds"] == [123, 124, 125, 126]
    assert "seed_spread" not in client.get(f"/api/runs/{run['id']}").json()["options"]  # the page reads a missing record as the old rule


@pytest.mark.parametrize("body", [
    {"mode": "music", "prompt": "Genre: ambient. A slow piano.", "options": {"duration": 30, "seed_spread": True}},
    {"mode": "vector", "prompt": "a fox", "options": {"seed_spread": False}},
    {"mode": "video", "prompt": "a fox runs", "options": {"seed_spread": True}},
])
def test_the_other_kinds_of_run_do_not_take_the_option(client, body):
    response = client.post("/api/runs", json=body)
    assert response.status_code == 422, response.text
    assert ["options", "seed_spread"] in [e["loc"][-2:] for e in response.json()["detail"]]


def test_a_non_boolean_option_is_refused(client):
    response = client.post("/api/runs", json={"mode": "generate", "prompt": "x", "options": {"width": 256, "height": 256, "steps": 3, "seed_spread": "yes"}})
    assert response.status_code == 422


def test_music_versions_still_have_neighbouring_seeds(client):
    """Only the Images tab changed: a track's versions are still `seed`, `seed + 1`, ... (their cards say "seeds 10-12")."""
    response = client.post("/api/runs", json={"mode": "music", "prompt": "Genre: ambient. A slow piano.", "options": {"duration": 30, "seed": 10, "tracks": 3}})
    assert response.status_code == 201, response.text
    job = client.app.state.jobs._job_for(client.app.state.db.get_run(response.json()["id"]))
    assert job["seeds"] == [10, 11, 12]
