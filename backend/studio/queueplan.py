"""Queue smarts: what the waiting jobs will take, when the line will be done, and how to put jobs that need the same model next to each other (DESIGN.md §47).

Everything here is pure: it is handed rows and numbers and gives numbers back, and reads no clock and no database, so every rule is tested exactly (`test_queueplan.py`).

The three things it does, and what each one will not do:

1. **Estimates** (`estimate_run`): how long a waiting job takes, from how long the same kind of job took HERE. A job of a kind that has never been made here has no estimate, and the answer is
   None: nothing is invented, and nothing is taken from another machine except the video table, which is the engine's own and says so. A time is the work of the job (what the worker is
   busy with); the time a model takes to LOAD is not in it, and the schedule says how many loads there will be (`model_changes`) instead of guessing their length.
2. **A schedule** (`schedule`): the job that is going, then each waiting job, each with the number of seconds from now at which it should be done, and whether it needs a different model
   from the one before it. The seconds are known only for as long as every job before them has an estimate: the first job with none makes the rest unknown ("a time is never made up").
3. **Grouping** (`group_by_model`): one step that puts waiting jobs that need the same model next to each other, so that a music track between two picture jobs does not cost two model
   changes. A job that cannot be moved (a reading that has already started) stays where it is. A step that would not make things better changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

from .video.estimate import median

IMAGE_MODES = ("generate", "edit")
HISTORY_USED = 20  # the newest finished jobs of a kind that an estimate is worked out from: enough for a median, few enough to follow the machine as it changes


@dataclass(frozen=True)
class Finished:
    """One job that was made here: what it was (enough to say what a similar one will take) and how long the person waited for it, from its start to its end."""

    mode: str
    model_id: str
    steps: int
    width: int
    height: int
    num_images: int
    options: Mapping[str, Any]
    took: float


@dataclass(frozen=True)
class Waiting:
    """One job that is waiting (or going): the same facts about it, before it is made."""

    id: str
    mode: str
    model_id: str
    steps: int
    width: int
    height: int
    num_images: int
    options: Mapping[str, Any]
    hidden: bool = False


def _scaled(value: Optional[float], other: Optional[float]) -> float:
    """`value / other`, or 1.0 when either is missing or is nothing (a size that was never recorded does not scale a time)."""
    if not value or not other:
        return 1.0
    return float(value) / float(other)


def estimate_run(job: Waiting, history: Sequence[Finished], *, music_default_seconds: float,
                 video: Optional[Callable[[Mapping[str, Any]], Optional[float]]] = None) -> Optional[float]:
    """About how many seconds the job will be busy, or None when nothing here says (DESIGN.md §47.4). `history` is the jobs made here, newest first.

    * **A picture** (Generate, Edit): the time of each picture the same model made in the same mode, scaled in proportion to the job's steps and pixels, taking the median of the newest
      twenty, times the number of pictures. Where the model has made none in this mode, its pictures in the other mode are used.
    * **A track**: the median of the seconds of work for each second of music, times the length asked for and the number of tracks.
    * **A drawing** (Vector): the median time of a drawing, times the number of versions; its size does not scale it.
    * **A clip**: the video engine's own rule (`video`, a function of the clip's options), which is the page's rule (`video/estimate.py`).
    * **A reading, a voice sample** and anything else: None. A reading's parts, a voice's length and the engine's speed are not something this has measured.
    """
    mode = job.mode
    if job.hidden:  # a voice sample or a new voice
        return None
    if mode in IMAGE_MODES:
        pool = [h for h in history if h.mode == mode and h.model_id == job.model_id and h.num_images > 0 and h.took > 0]
        if not pool:
            pool = [h for h in history if h.mode in IMAGE_MODES and h.model_id == job.model_id and h.num_images > 0 and h.took > 0]
        pool = pool[:HISTORY_USED]
        if not pool:
            return None
        per_picture = [h.took / h.num_images * _scaled(job.steps, h.steps) * _scaled(job.width * job.height if job.width and job.height else None, h.width * h.height if h.width and h.height else None)
                       for h in pool]
        return median(per_picture) * max(1, job.num_images)
    if mode == "music":
        pool = [h for h in history if h.mode == "music" and h.model_id == job.model_id and h.took > 0][:HISTORY_USED]
        if not pool:
            return None
        rates = [h.took / (float(h.options.get("duration") or music_default_seconds) * max(1, h.num_images)) for h in pool]
        return median(rates) * float(job.options.get("duration") or music_default_seconds) * max(1, job.num_images)
    if mode == "vector":
        pool = [h for h in history if h.mode == "vector" and h.took > 0][:HISTORY_USED]
        if not pool:
            return None
        return median([h.took / max(1, h.num_images) for h in pool]) * max(1, job.num_images)
    if mode == "video" and video is not None:
        return video(job.options)
    return None


@dataclass(frozen=True)
class Slot:
    """What the schedule needs to know of a waiting job."""

    id: str
    model_key: str
    estimate_s: Optional[float]


def count_model_changes(keys: Sequence[str], start: Optional[str]) -> int:
    """How many times the model in memory has to change along `keys`, starting from `start` (the model that is loaded or going; None when nothing is). A job that needs a model while
    none is loaded counts: it is a load."""
    changes, previous = 0, start
    for key in keys:
        if key != previous:
            changes += 1
        previous = key
    return changes


def schedule(slots: Sequence[Slot], *, running_remaining_s: Optional[float], running_key: Optional[str], loaded_key: Optional[str]) -> dict[str, Any]:
    """When each waiting job should be done, and how many model changes the line has (DESIGN.md §47.3).

    `running_remaining_s` is how long the job that is going has left (None when there is none going, or when it has no estimate: then nothing after it can be told, and the answer for each
    waiting job is None); `running_key` is its model; `loaded_key` the model in memory when nothing is going. Returns `{"jobs": [{"id", "eta_s", "model_change"} ...], "total_s",
    "model_changes"}`; `eta_s` and `total_s` are seconds from now, or None from the first job whose time is not known."""
    going = running_key is not None
    cursor: Optional[float] = running_remaining_s if going else 0.0  # None: the job that is going has no estimate, so nothing after it can be told
    previous = running_key if going else loaded_key
    jobs = []
    changes = 0
    for slot in slots:
        change = slot.model_key != previous
        changes += 1 if change else 0
        previous = slot.model_key
        if cursor is not None and slot.estimate_s is not None:
            cursor += slot.estimate_s
            eta: Optional[float] = round(cursor, 1)
        else:
            cursor = None
            eta = None
        jobs.append({"id": slot.id, "eta_s": eta, "model_change": change})
    return {"jobs": jobs, "total_s": None if cursor is None else round(cursor, 1), "model_changes": changes}


def group_by_model(order: Sequence[tuple[str, str, bool]], current_key: Optional[str]) -> list[str]:
    """The waiting jobs put so that those that need the same model are next to each other; `order` is (id, model key, movable) in the order they will be worked on.

    The model that is in memory (or going) comes first, then the others in the order each first appears; inside a group the jobs keep their order. A job that is not movable stays at its own
    place, and the movable ones fill the places that are left. If the result would have MORE model changes than the order it began with (a job that stays where it is can split a group),
    the order is returned as it was, so this never makes a queue worse."""
    ids = [item[0] for item in order]
    movable = [item for item in order if item[2]]
    keys_in_order: list[str] = []
    for _, key, _ in movable:
        if key not in keys_in_order:
            keys_in_order.append(key)
    if current_key is not None and current_key in keys_in_order:
        keys_in_order.remove(current_key)
        keys_in_order.insert(0, current_key)
    grouped = [item for key in keys_in_order for item in movable if item[1] == key]
    queue = iter(grouped)
    result = [id_ if not item[2] else next(queue)[0] for id_, item in zip(ids, order)]
    before = count_model_changes([item[1] for item in order], current_key)
    by_id = {item[0]: item[1] for item in order}
    after = count_model_changes([by_id[i] for i in result], current_key)
    return result if after <= before else ids
