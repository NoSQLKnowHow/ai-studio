"""How long a clip takes, worked out on the server (DESIGN.md §46.8 and §47.4).

The page has always worked this out for the Video tab (`frontend/src/video.ts`: `estimateSeconds`, `workSeconds`, `estimateFromHistory`, `estimateClip`). From release 1.28 the QUEUE also
needs it, for every clip that is waiting, and the Queue panel is told one number for each job whatever its kind, so the server works it out. This file is that code in Python, line for
line, and **the two must give the same numbers**: `backend/tests/video_estimate_vectors.json` holds inputs and the answers the page's code gives, and both `test_video_estimate.py`
(this file) and `frontend/src/videoestimate.test.ts` (the page's) are made to agree with it. Change one and the other test says so.

The rule, in short: the engine's table (measured on one setup of one machine) gives the SHAPE of the time (longer clips cost more than in proportion; a bigger picture costs in proportion
to its pixels, above a fixed cost that is the loading); the clips THIS installation has made give the LEVEL, whenever it has made some of about the length asked for. Nothing here reads a
clock or the database: the table and the clips' times are handed in, in the shape `limits.video.estimate` has.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence


def _points(table: Mapping[str, Any]) -> list[tuple[float, float]]:
    return sorted(((float(x), float(y)) for x, y in table.get("points") or []), key=lambda point: point[0])


def estimate_seconds(table: Mapping[str, Any], seconds: float, width: int, height: int, fps: float = 24) -> float:
    """The table's time for a clip: (seconds of video, seconds of work) at the reference size, joined by straight lines, the last slope carried on past the last point; only the part above the
    fixed cost grows with the picture, in proportion to its pixels; another frame rate counts as the length it would be at 24 (more frames, more work)."""
    points = _points(table)
    if not points:
        return 0.0
    if len(points) == 1:
        return points[0][1]
    at = seconds * fps / 24
    i = 1
    while i < len(points) - 1 and at > points[i][0]:  # the segment the length is on, or the last one (so its slope is carried on)
        i += 1
    (x0, y0), (x1, y1) = points[i - 1], points[i]
    work = y0 + (y1 - y0) * (at - x0) / (x1 - x0)
    overhead = points[0][1]
    scale = (width * height) / float(table["reference_pixels"])
    return overhead + max(0.0, work - overhead) * scale


def work_seconds(table: Mapping[str, Any], seconds: float, width: int, height: int, fps: float = 24) -> float:
    """The part of a clip's time that grows with the clip: what the table says above its fixed cost."""
    points = _points(table)
    if not points:
        return 0.0
    return max(0.0, estimate_seconds(table, seconds, width, height, fps) - points[0][1])


def length_bucket(seconds: float, edges: Sequence[float]) -> int:
    """Which length bucket a length is in: the first whose upper edge it does not pass, or the one above the last edge."""
    ordered = sorted(edges)
    for index, edge in enumerate(ordered):
        if seconds <= edge:
            return index
    return len(ordered)


def median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def estimate_from_history(table: Mapping[str, Any], seconds: float, width: int, height: int, fps: float = 24) -> Optional[tuple[float, int]]:
    """The time of a clip worked out from the clips made HERE: (seconds, how many clips it was worked out from), or None when none is of about this length.

    The fixed part of a run is taken from the SHORTEST clip made here (its time less its work); the rate is the MEDIAN, over the clips in the SAME length bucket, of the time above that fixed
    part divided by the work the table's shape says the clip has (the shortest clip is left out of its own bucket's rate when others are there); the estimate is the fixed part plus the
    rate times the work asked for (`frontend/src/video.ts`, `estimateFromHistory`)."""
    edges = [float(edge) for edge in table.get("buckets") or []]
    samples = []
    for clip in table.get("history") or []:
        if not (clip["took"] > 0 and clip["seconds"] > 0 and clip["width"] > 0 and clip["height"] > 0 and clip["fps"] > 0):
            continue
        work = work_seconds(table, clip["seconds"], clip["width"], clip["height"], clip["fps"])
        if work > 0:  # a table with nothing above its fixed cost cannot say what a clip's work is
            samples.append({"took": float(clip["took"]), "work": work, "bucket": length_bucket(clip["seconds"], edges)})
    target = length_bucket(seconds, edges)
    same = [clip for clip in samples if clip["bucket"] == target]
    if not same:
        return None
    shortest = samples[0]
    for clip in samples[1:]:  # the same choice the page makes: least work, then least time, the earlier of equals
        if clip["work"] < shortest["work"] or (clip["work"] == shortest["work"] and clip["took"] < shortest["took"]):
            shortest = clip
    fixed = max(0.0, shortest["took"] - shortest["work"])
    pool = [clip for clip in same if clip is not shortest] if len(same) > 1 else same
    rate = median([max(0.0, (clip["took"] - fixed) / clip["work"]) for clip in pool])
    return fixed + rate * work_seconds(table, seconds, width, height, fps), len(same)


def estimate_clip(table: Optional[Mapping[str, Any]], seconds: float, width: int, height: int, fps: float = 24) -> Optional[tuple[float, str]]:
    """How long a clip will take and from what: (seconds, "history" or "table"), the clips made here if there are some of about this length, else the table. None for no table."""
    if not table or not table.get("points"):
        return None
    from_history = estimate_from_history(table, seconds, width, height, fps)
    if from_history is not None:
        return from_history[0], "history"
    return estimate_seconds(table, seconds, width, height, fps), "table"
