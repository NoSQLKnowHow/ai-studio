"""The server's video time estimate gives the page's numbers (DESIGN.md §46.8 and §47.4).

The Queue panel is told one time for every job, so the server works out a clip's time; the Video tab's form and cards have always worked it out on the page (`frontend/src/video.ts`).
They must say the same thing, or a clip's card would say 3 minutes and the queue 4. `video_estimate_vectors.json` holds inputs and the answers the PAGE's code gives for them (made by
running that code), 130 of them over ten situations: the measured table with no clips made here, one clip, several, a tiny test clip, clips of equal work, nonsense that is left out, a
table of one point or none, one with nothing above its fixed cost, and points out of order. This file holds the port to those answers, and `frontend/src/videoestimate.test.ts` holds the
page's own code to them too: change either side and the other's test says so.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from studio.video.estimate import estimate_clip, estimate_from_history, estimate_seconds, length_bucket, median, work_seconds

VECTORS = json.loads((Path(__file__).parent / "video_estimate_vectors.json").read_text())
ROWS = [(case["name"], case["table"], query) for case in VECTORS["cases"] for query in case["queries"]]
IDS = [f"{name} | {q['seconds']} s {q['width']}x{q['height']} {q['fps']} fps" for name, _, q in ROWS]


def test_there_are_vectors_for_every_situation_the_estimate_has():
    assert len(VECTORS["cases"]) == 10 and all(len(case["queries"]) == 13 for case in VECTORS["cases"])


@pytest.mark.parametrize("name, table, q", ROWS, ids=IDS)
def test_the_port_gives_the_pages_numbers(name, table, q):
    args = (q["seconds"], q["width"], q["height"], q["fps"])
    if table["points"]:
        assert estimate_seconds(table, *args) == pytest.approx(q["estimate_seconds"], rel=1e-9, abs=1e-9)
    assert work_seconds(table, *args) == pytest.approx(q["work_seconds"], rel=1e-9, abs=1e-9)
    history = estimate_from_history(table, *args)
    if q["from_history"] is None:
        assert history is None
    else:
        assert history is not None and history[0] == pytest.approx(q["from_history"]["seconds"], rel=1e-9, abs=1e-9) and history[1] == q["from_history"]["samples"]
    found = estimate_clip(table, *args)
    if q["clip"] is None:
        assert found is None
    else:
        assert found is not None and found[0] == pytest.approx(q["clip"]["seconds"], rel=1e-9, abs=1e-9) and found[1] == q["clip"]["from"]


def test_a_single_clip_made_here_is_its_own_estimate_for_its_own_length():
    table = {"points": [[0, 45], [5, 154], [10, 293]], "reference_pixels": 1280 * 704, "buckets": [5, 10, 20, 30],
             "history": [{"seconds": 5, "width": 1280, "height": 704, "fps": 24, "took": 186}]}
    assert estimate_clip(table, 5, 1280, 704) == (186.0, "history")
    assert estimate_clip({**table, "history": []}, 5, 1280, 704) == (154.0, "table")  # none made here: the table, and it says so


def test_no_table_is_no_estimate_and_a_table_with_no_points_too():
    assert estimate_clip(None, 5, 1280, 704) is None and estimate_clip({"points": []}, 5, 1280, 704) is None


def test_the_buckets_and_the_median_are_what_the_page_has():
    assert [length_bucket(s, [5, 10, 20, 30]) for s in (0.5, 5, 5.1, 10, 20.1, 30, 31)] == [0, 0, 1, 1, 3, 3, 4]
    assert median([3, 1, 2]) == 2 and median([4, 1, 3, 2]) == 2.5
