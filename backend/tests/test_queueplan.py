"""Queue smarts, the rules (DESIGN.md §47.3, §47.4, §47.7): what a waiting job will take, when the line will be done, and the grouping of jobs by model.

`queueplan.py` is pure, so every rule is checked here with no server and no database. What these protect, in a person's terms:
  - **an estimate is never made up**: a kind of job that was never made here has none (the answer is None), not a guess, and a job after one with no estimate has no time either;
  - **an estimate follows the machine**: twice as many steps, or twice the pixels, is twice the time; a job that took 60 s last time is about 60 s now;
  - **grouping never makes a queue worse and never moves what cannot be moved**: tested on 2,000 random queues for the properties that must hold for every one of them.
"""

from __future__ import annotations

import random

import pytest

from studio.queueplan import Finished, Slot, Waiting, count_model_changes, estimate_run, group_by_model, schedule

MUSIC_DEFAULT = 60.0


def finished(mode="generate", model_id="qwen", steps=20, width=1024, height=1024, num_images=1, took=60.0, **options) -> Finished:
    return Finished(mode, model_id, steps, width, height, num_images, options, took)


def waiting(mode="generate", model_id="qwen", steps=20, width=1024, height=1024, num_images=1, hidden=False, **options) -> Waiting:
    return Waiting("run", mode, model_id, steps, width, height, num_images, options, hidden)


def est(job: Waiting, history: list[Finished], video=None):
    return estimate_run(job, history, music_default_seconds=MUSIC_DEFAULT, video=video)


# ---------------------------------------------------------------- an estimate is not made up
def test_a_kind_of_job_that_was_never_made_here_has_no_estimate():
    assert est(waiting(), []) is None
    assert est(waiting("music", "ace"), [finished(model_id="qwen")]) is None  # pictures say nothing of a track
    assert est(waiting("vector"), [finished(mode="generate")]) is None


def test_a_reading_a_voice_sample_and_anything_unmeasured_have_none():
    assert est(waiting("speech"), [finished()]) is None
    assert est(waiting("generate", hidden=True), [finished()]) is None  # a voice sample or a new voice
    assert est(waiting("video"), [finished()]) is None  # no way to work a clip out was given


def test_the_other_models_pictures_say_nothing_of_this_ones():
    assert est(waiting(model_id="flux"), [finished(model_id="qwen", took=30)]) is None


# ---------------------------------------------------------------- pictures
def test_a_picture_takes_as_long_as_the_same_picture_did_and_a_job_of_several_takes_that_many_times():
    history = [finished(took=60)]
    assert est(waiting(), history) == pytest.approx(60)
    assert est(waiting(num_images=4), history) == pytest.approx(240)
    assert est(waiting(), [finished(num_images=2, took=120)]) == pytest.approx(60)  # a job of two that took 120 s is 60 s a picture


def test_steps_and_pixels_scale_the_time_in_proportion():
    history = [finished(steps=20, width=1024, height=1024, took=60)]
    assert est(waiting(steps=40), history) == pytest.approx(120)
    assert est(waiting(steps=10), history) == pytest.approx(30)
    assert est(waiting(width=2048, height=1024), history) == pytest.approx(120)
    assert est(waiting(steps=40, width=2048, height=2048), history) == pytest.approx(480)


def test_the_median_of_the_newest_twenty_is_used_so_one_odd_job_does_not_move_it():
    history = [finished(took=61), finished(took=59), finished(took=600), finished(took=60), finished(took=62)]  # one job was slowed by something else
    assert est(waiting(), history) == pytest.approx(61)
    old = [finished(took=1000)] * 30  # the twenty newest are the ones used: these thirty older ones are not looked at past twenty
    assert est(waiting(), [finished(took=50)] * 20 + old) == pytest.approx(50)


def test_a_picture_made_in_the_other_mode_is_used_when_this_mode_has_none_but_this_mode_comes_first():
    assert est(waiting("edit"), [finished(mode="generate", took=40)]) == pytest.approx(40)
    assert est(waiting("edit"), [finished(mode="generate", took=40), finished(mode="edit", took=90)]) == pytest.approx(90)


def test_a_size_that_was_never_recorded_does_not_change_a_time():
    assert est(waiting(width=0, height=0), [finished(took=60)]) == pytest.approx(60)
    assert est(waiting(), [finished(width=0, height=0, took=60)]) == pytest.approx(60)


# ---------------------------------------------------------------- tracks, drawings and clips
def test_a_track_takes_its_rate_per_second_of_music_times_the_length_asked_for():
    history = [finished("music", "ace", duration=30, took=90)]  # 3 s of work for each second
    assert est(waiting("music", "ace", duration=60), history) == pytest.approx(180)
    assert est(waiting("music", "ace", duration=60, num_images=2), history) == pytest.approx(360)
    assert est(waiting("music", "ace"), history) == pytest.approx(180)  # no length given: the default (60 s)
    assert est(waiting("music", "ace", duration=60), [finished("music", "ace", took=120)]) == pytest.approx(120)  # a past track with no length given was the default's


def test_a_drawing_takes_the_median_time_of_a_drawing_whatever_its_size():
    assert est(waiting("vector", width=512), [finished("vector", took=20), finished("vector", took=40), finished("vector", took=30)]) == pytest.approx(30)
    assert est(waiting("vector", num_images=2), [finished("vector", took=20)]) == pytest.approx(40)


def test_a_clip_is_the_video_engines_own_rule_and_a_rule_that_cannot_say_is_none():
    assert est(waiting("video", seconds=5), [], video=lambda options: 154.0 if options["seconds"] == 5 else None) == pytest.approx(154)
    assert est(waiting("video", seconds=7), [], video=lambda options: None) is None


# ---------------------------------------------------------------- the schedule
def slots(*items):
    return [Slot(f"j{n}", key, seconds) for n, (key, seconds) in enumerate(items, 1)]


def test_each_job_is_done_when_the_ones_before_it_and_it_are_done():
    plan = schedule(slots(("image", 60), ("image", 30), ("image", 10)), running_remaining_s=15, running_key="image", loaded_key="image")
    assert [job["eta_s"] for job in plan["jobs"]] == [75, 105, 115] and plan["total_s"] == 115 and plan["model_changes"] == 0


def test_with_nothing_going_the_first_job_starts_now():
    plan = schedule(slots(("image", 60), ("image", 30)), running_remaining_s=None, running_key=None, loaded_key="image")
    assert [job["eta_s"] for job in plan["jobs"]] == [60, 90] and plan["total_s"] == 90


def test_the_first_job_with_no_estimate_makes_every_time_after_it_unknown():
    plan = schedule(slots(("image", 60), ("image", None), ("image", 10)), running_remaining_s=0, running_key="image", loaded_key="image")
    assert [job["eta_s"] for job in plan["jobs"]] == [60, None, None] and plan["total_s"] is None  # a time is never made up


def test_a_job_going_with_no_estimate_makes_all_of_them_unknown():
    plan = schedule(slots(("image", 60)), running_remaining_s=None, running_key="image", loaded_key="image")
    assert plan["jobs"][0]["eta_s"] is None and plan["total_s"] is None


def test_an_empty_line_is_done_now_and_a_job_going_alone_is_done_when_it_is():
    assert schedule([], running_remaining_s=None, running_key=None, loaded_key=None) == {"jobs": [], "total_s": 0.0, "model_changes": 0}
    assert schedule([], running_remaining_s=42.0, running_key="image", loaded_key="image")["total_s"] == 42.0


def test_a_job_that_needs_another_model_is_marked_and_counted():
    plan = schedule(slots(("image", 1), ("music", 1), ("music", 1), ("image", 1)), running_remaining_s=0, running_key="image", loaded_key="image")
    assert [job["model_change"] for job in plan["jobs"]] == [False, True, False, True] and plan["model_changes"] == 2


def test_with_nothing_in_memory_the_first_job_is_a_load_and_counts():
    plan = schedule(slots(("image", 1), ("image", 1)), running_remaining_s=None, running_key=None, loaded_key=None)
    assert [job["model_change"] for job in plan["jobs"]] == [True, False] and plan["model_changes"] == 1


def test_the_model_a_job_that_is_going_holds_is_what_the_next_job_is_compared_with():
    plan = schedule(slots(("music", 1)), running_remaining_s=5, running_key="music", loaded_key="image")  # image was loaded, but music is going
    assert plan["jobs"][0]["model_change"] is False


def test_count_model_changes():
    assert count_model_changes(["a", "a", "b", "a"], "a") == 2 and count_model_changes(["a", "b"], None) == 2 and count_model_changes([], "a") == 0


# ---------------------------------------------------------------- grouping by model
def grouped(order, current=None):
    return group_by_model(order, current)


def test_jobs_that_need_the_same_model_are_put_together_starting_with_the_model_that_is_loaded():
    order = [("a", "music", True), ("b", "image", True), ("c", "music", True), ("d", "image", True)]
    assert grouped(order, "image") == ["b", "d", "a", "c"]  # image is in memory: its jobs first
    assert grouped(order, "music") == ["a", "c", "b", "d"]
    assert grouped(order, None) == ["a", "c", "b", "d"]  # nothing loaded: the groups in the order each first appears


def test_inside_a_group_the_order_is_kept_and_a_queue_already_grouped_is_left_alone():
    assert grouped([("a", "x", True), ("b", "y", True), ("c", "x", True), ("d", "y", True), ("e", "x", True)], "x") == ["a", "c", "e", "b", "d"]
    order = [("a", "x", True), ("b", "x", True), ("c", "y", True)]
    assert grouped(order, "x") == ["a", "b", "c"]


def test_a_job_that_cannot_be_moved_stays_where_it_is_and_the_others_fill_the_rest():
    order = [("a", "x", True), ("L", "y", False), ("b", "x", True), ("c", "y", True)]
    result = grouped(order, "x")
    assert result[1] == "L" and sorted(result) == ["L", "a", "b", "c"]


def test_a_result_that_would_have_more_model_changes_is_not_used():
    # the locked job in the middle splits the movable jobs' groups: any regrouping here could only make it worse, so the order is returned as it was
    order = [("a", "x", True), ("L", "y", False), ("b", "x", True)]
    assert grouped(order, "x") == ["a", "L", "b"]


def test_nothing_waiting_and_one_job_are_left_alone():
    assert grouped([], "x") == [] and grouped([("a", "x", True)], "y") == ["a"]


def random_queue(rng: random.Random):
    keys = ["image", "music", "video:fake:distilled", "speech:kokoro:v1"]
    size = rng.randint(0, 9)
    order = [(f"r{n}", rng.choice(keys), rng.random() < 0.8) for n in range(size)]
    return order, rng.choice([None, *keys])


def test_on_two_thousand_random_queues_grouping_is_a_permutation_that_never_makes_things_worse_and_never_moves_a_locked_job():
    rng = random.Random(20261129)
    improved = 0
    for _ in range(2000):
        order, current = random_queue(rng)
        ids = [item[0] for item in order]
        keys = {item[0]: item[1] for item in order}
        result = grouped(order, current)
        assert sorted(result) == sorted(ids)  # the same jobs, none lost and none twice
        assert all(result[i] == ids[i] for i, item in enumerate(order) if not item[2])  # a locked job is at its own place
        before, after = count_model_changes([keys[i] for i in ids], current), count_model_changes([keys[i] for i in result], current)
        assert after <= before  # never worse
        improved += after < before
        again = grouped([(i, keys[i], next(o[2] for o in order if o[0] == i)) for i in result], current)
        assert again == result  # grouping a grouped queue changes nothing
    assert improved > 300  # and the test is not vacuous: many of the random queues were made better
