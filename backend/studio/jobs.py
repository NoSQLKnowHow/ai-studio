"""The job queue and its dispatch to the GPU worker (DESIGN.md §5.5a, §9).

The database is the source of truth for the queue: queued runs survive a restart and
are picked up again in order. One run executes at a time. Everything here runs on
the event loop; slow file work (thumbnails, deletes) is pushed to threads.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from contextlib import suppress
from pathlib import Path
from typing import Any, Optional

from . import __version__, fourk, sysinfo
from . import imagemodels
from . import musicmodels as music_models
from . import inputs as inputs_mod
from . import presets as P
from . import seeds as seeds_mod
from . import vector as vector_mod
from . import vectorrun
from . import wavfile
from .config import Settings
from .db import Database
from .events import EventBus
from .projects import normalize_name
from .runspec import ResolvedRun, RunRequestError
from .speech import registry as speech_registry
from .speech.service import ReadingRefused, ReadingSpec, SpeechService
from . import bigedit, localedit, tiffmaster
from .queueplan import Finished, Slot, Waiting, count_model_changes, estimate_run, group_by_model, schedule
from .video import VIDEO, registry as video_registry, video_limits
from .video.estimate import estimate_clip
from .video.job import CLIP_NAME
from .video.service import VideoRefused, VideoService
from .pipelines.base import PipelineError
from .serialize import format_ts, parse_ts, purge_time, run_payload, utcnow
from .storage import Storage, StorageError
from .upscaler import UpscalerUnavailable, make_upscaler
from .worker_client import WorkerClient, WorkerGone, worker_env

log = logging.getLogger("studio.jobs")

RUN_EVENTS = frozenset({"run_started", "progress", "image_done", "track_done", "piece_done", "video_done", "run_finished", "run_failed", "run_canceled"})
FAKE_MODEL_ID = "fake-pipeline"
FAKE_MUSIC_MODEL_ID = "fake-music"
KINDS = ("image", "music")  # the two kinds named by the model-loading API; only one model is ever loaded (DESIGN.md §26.4)
SPEECH = "speech"  # the third kind (DESIGN.md §38.3): one speech engine in one variant, so its worker is identified by `model_key`
MUSIC = "music"  # since 1.31 a music model is one of three (DESIGN.md §51), so its worker is identified by `model_key` too: "music:<model id>:"


def model_key(kind: str, engine: str = "", variant: str = "") -> str:
    """What identifies the worker that holds a model: "image" (Qwen-Image 2.1, the studio's own), "image:<model>:" (another image model, DESIGN.md §52), "music:<model>:", "speech:<engine>:<variant>"
    or "video:<engine>:<variant>". Two speech workers are different models
    (a different engine, or a different checkpoint of one engine), so changing from one to the other stops the loaded one first; so does a video clip's quality (DESIGN.md §46.6),
    and so does a music model (MiniMax-Music3, Stable Audio 3.0 and ACE-Step 1.5 are three workers, never two at once: §51.3)."""
    if kind == "image" and engine and engine != imagemodels.DEFAULT_ID:  # the studio's own image model keeps the plain key it has always had: every run before 1.32 is its
        return f"image:{engine}:"
    return f"{kind}:{engine}:{variant}" if kind in (SPEECH, VIDEO, MUSIC) else kind


def key_kind(key: Optional[str]) -> Optional[str]:
    """The kind ("image", "music", "speech" or "video") of a model key."""
    return None if key is None else key.split(":", 1)[0]


def key_engine(key: Optional[str]) -> Optional[str]:
    """The engine or model id inside a model key ("z-image" in "image:z-image:", "ace-step" in "music:ace-step:"), or None for a key that has none ("image", None)."""
    parts = (key or "").split(":")
    return parts[1] or None if len(parts) > 1 else None
SHUTDOWN_MESSAGE = "Interrupted because the server was stopped."
PROBE_TIMEOUT_SECONDS = 300  # importing torch + diffusers can be slow on a cold start
SWEEP_INTERVAL_SECONDS = 24 * 3600  # how often old runs are expired (once at start-up, then daily)
SWEEP_BATCH = 200  # runs removed per database transaction, so a first sweep of thousands never stalls the server
UPLOAD_SWEEP_SECONDS = 3600  # how often staged uploads nobody claimed are removed (and once at start-up)
FINISHED = frozenset({"done", "failed", "canceled"})
WORKER_RESTART_HINT = "The worker is restarted automatically for the next job; the server log has details."


class QueueFull(Exception):
    pass


class RunNotFound(Exception):
    pass


class PromptRefRefused(Exception):
    """A run was asked for from a saved prompt that is not there, or is in the bin (DESIGN.md §37.4). `status` and `code` are the response's."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class VariationRefused(Exception):
    """A run was asked for as More like this of a run that is not there, or is in the bin (DESIGN.md §43.6). `status` and `code` are the response's."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class RunConflict(Exception):
    pass


QUEUE_PAUSED_KEY = "queue_paused"  # the `meta` row that remembers Pause across a restart (DESIGN.md section 47.5)


class QueueMoveRefused(Exception):
    """A request to move a waiting run that cannot be done (DESIGN.md section 40.2). `status` and `code` are the response's: 404 `not_found`, 409 `not_movable` (the run
    has started, or is not waiting) or `queue_changed` (the run it was to be put next to is no longer waiting), 422 `invalid`."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


class RunAlwaysKept(RunConflict):
    """A reading cannot stop being kept: it never expires (DESIGN.md §38.8). A kind of conflict with a code of its own, so the page can say it plainly."""


class ImageNotFound(Exception):
    """No such result image, or its file is gone."""


class PictureConflict(Exception):
    """A picture or track cannot be sent to the bin, restored or deleted just now (DESIGN.md §33.2). `code` is the code of the API's `409`."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


class ProjectNotFound(Exception):
    """No such project (DESIGN.md §32)."""


class ProjectNameTaken(Exception):
    """Another project already has this name, ignoring case (DESIGN.md §32.4)."""


class InputStorageError(Exception):
    """The inputs of a new run could not be copied (usually: the disk is full)."""


class _MemoryShortfall(Exception):
    """There is not enough free memory to load a model (the message says how much is needed)."""


class ModelRefused(Exception):
    """Loading or unloading the model on request was not possible (DESIGN.md §25.2). `status` is the HTTP answer."""

    def __init__(self, status: int, code: str, detail: str, hint: Optional[str] = None):
        super().__init__(detail)
        self.status, self.code, self.detail, self.hint = status, code, detail, hint


class JobManager:
    def __init__(self, settings: Settings, db: Database, storage: Storage, bus: EventBus):
        self.settings = settings
        self.db = db
        self.storage = storage
        self.bus = bus
        # One worker process per model, never both alive: `_worker` is the one in use (or the last one used).
        self._clients = {"image": WorkerClient(settings, self._on_worker_event, "image")}  # a music, speech or video worker is added when first needed
        self._worker = self._clients["image"]
        self._model: Optional[str] = None  # the model key the worker state is about ("image", "music", "speech:<engine>:<variant>"); None when nothing is loaded
        self._wakeup = asyncio.Event()
        self._run_events: asyncio.Queue = asyncio.Queue()
        self._current: Optional[str] = None
        self._progress: dict[str, dict[str, Any]] = {}
        self._cancel_requested: set[str] = set()  # running runs the user has asked to stop
        # The clean-up process of the vector run that is in its trace stage, so that Cancel can stop it at once (DESIGN.md §31.12.5); None otherwise
        self._tracing: Optional[asyncio.subprocess.Process] = None
        self.vector_job_timeout = vectorrun.JOB_TIMEOUT_SECONDS  # an attribute and not a constant so that a test can make it short
        self._making_4k: dict[str, asyncio.Future] = {}  # image id -> the build in progress (DESIGN.md §27.3)
        self._enlarging: dict[str, asyncio.Future] = {}  # image id -> the enlargement in progress (DESIGN.md §28.3)
        # One heavy thing at a time on the GPU: a run (from picking it up to its last event) or an enlargement (DESIGN.md §28.3). A
        # lock hands itself on in the order it was asked, so an enlargement asked for during a run goes next, ahead of the runs
        # still queued, and a run asked for during an enlargement waits the few seconds it takes.
        self._gpu_gate = asyncio.Lock()
        self._enlarge_waiting: list[str] = []  # image ids whose enlargement is waiting for its turn, oldest first
        self.upscaler = make_upscaler(settings)
        self.speech = SpeechService(settings, db, storage)  # what a reading means (DESIGN.md §38.6); this class owns the queue and the worker it runs on
        self.video = VideoService(settings, db, storage)  # what a clip means (DESIGN.md §46); this class owns the queue and the worker it runs on
        self._worker_state: dict[str, Optional[str]] = {"state": "unloaded", "detail": None, "hint": None}
        self._load_progress: Optional[dict[str, Any]] = None  # the last report of the worker that is loading: how much of the model is in the cache, how long it has taken (DESIGN.md section 39)
        self._load_after: Optional[str] = None  # the model key that was unloaded to make room for the one that is loading, for the page to say so
        self._worker_info: Optional[dict[str, Any]] = None
        self._task: Optional[asyncio.Task] = None
        self._probe_task: Optional[asyncio.Task] = None
        self._janitor_task: Optional[asyncio.Task] = None
        self._uploads_task: Optional[asyncio.Task] = None
        self._probe: dict[str, Any] = {"state": "pending"}
        self._image_probes: dict[str, dict[str, Any]] = {model_id: {"state": "pending"} for model_id in self._other_image_ids()}  # image model id -> its start-up check (§52.6); Qwen-Image 2.1's is `_probe`
        self._music_probes: dict[str, dict[str, Any]] = {model_id: {"state": "pending"} for model_id in music_models.ids()}  # music model id -> the result of its start-up check (§51)
        self._speech_probes: dict[str, dict[str, Any]] = {}  # engine id -> the result of its start-up check (DESIGN.md §38.3)
        self._video_probes: dict[str, dict[str, Any]] = {}  # video engine id -> the result of its start-up check (DESIGN.md §46.6)
        self._video_check_task: Optional[asyncio.Task] = None  # the check the person asked for again (`recheck_video`), while it runs
        self._video_check_at: float = -1e9  # when it was last asked for, on the monotonic clock, for the rate limit
        self._unload_at: Optional[float] = None
        # Pause (DESIGN.md section 47.5): while it is on, the loop starts no new job; the one that is going finishes. Kept in the database, so a restart does not forget it.
        self._queue_paused: bool = self.db.meta_get(QUEUE_PAUSED_KEY) == "1"
        # Starting and stopping the worker process happen one at a time: a run starting it, a Load, an Unload and the
        # idle timeout. Without this a click could meet a worker that is half stopped (DESIGN.md §25.3).
        self._lifecycle = asyncio.Lock()

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        recovered = self.db.recover_interrupted(utcnow())
        if recovered:
            log.warning("marked %d run(s) interrupted by a previous shutdown as failed", len(recovered))
        self._probe_task = asyncio.create_task(self._run_probe(), name="capability-probe")
        self._task = asyncio.create_task(self._loop(), name="job-loop")
        self._uploads_task = asyncio.create_task(self._upload_janitor(), name="upload-janitor")
        if self.settings.retention_days > 0:
            self._janitor_task = asyncio.create_task(self._janitor(), name="expiry-janitor")
        else:
            log.info("auto-expiry is off (STUDIO_RETENTION_DAYS=0): runs are kept until you delete them")

    async def stop(self) -> None:
        busy = self._current is not None  # read before cancelling: the loop clears it on the way out
        # First, before the loop is cancelled: the loop gives up the GPU gate on its way out, and an enlargement that is waiting for
        # it would take its turn and start a process of its own in the middle of a shutdown.
        for flight in list(self._enlarging.values()):  # an enlargement waiting its turn, or its process
            flight.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await flight
        for check in (self._probe_task, self._video_check_task):
            if check is not None:
                check.cancel()
                with suppress(asyncio.CancelledError):
                    await check
        for name in ("_uploads_task", "_janitor_task"):
            task = getattr(self, name)
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                setattr(self, name, None)
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self._worker.stop(busy=busy)

    # ------------------------------------------------------------ queries
    @property
    def model_id(self) -> str:
        return self.model_id_for("image")

    def _make_client(self, key: str) -> WorkerClient:
        """A worker client for a speech or video model key ("speech:<engine>:<variant>", "video:<engine>:<variant>"), not yet remembered."""
        kind, engine, variant = key.split(":", 2)
        return WorkerClient(self.settings, self._on_worker_event, kind, engine, variant)

    def _client_for(self, key: str) -> WorkerClient:
        """The worker client for a model key; a speech or video engine's client is made, and remembered, the first time a worker is wanted for it."""
        client = self._clients.get(key)
        if client is None:
            client = self._clients[key] = self._make_client(key)
        return client

    def model_id_for(self, kind: str) -> str:
        if key_kind(kind) == SPEECH:  # a model key "speech:<engine>:<variant>": the engine's model as the person set it, or its own
            engine = kind.split(":")[1]
            return self.settings.speech_model_for(engine) or speech_registry.info(engine).model_id
        if key_kind(kind) == VIDEO:  # "video:<engine>:<variant>": what the Model filter tells Draft from Final by (DESIGN.md §46.16 item 23)
            _kind, engine, variant = kind.split(":", 2)
            return f"{video_registry.info(engine).model_id} · {variant}"
        if key_kind(kind) == MUSIC:  # "music:<model>:" (or a bare "music", the default model): the repository the person set, or the fake's own id
            chosen = music_models.info(kind.split(":")[1] if ":" in kind else self.settings.music_default)
            return chosen.fake_id if self.settings.pipeline == "fake" else self.settings.music_repo_for(chosen.id)
        if key_kind(kind) == "image" and key_engine(kind):  # "image:<model>:" (DESIGN.md §52): the repository its manifest names, or the fake's own id
            other = self.settings.image_registry().info(key_engine(kind))
            return other.fake_id if self.settings.pipeline == "fake" else other.repo
        return FAKE_MODEL_ID if self.settings.pipeline == "fake" else self.settings.model

    def worker_status(self) -> dict[str, Any]:
        unload_at = None
        if self._unload_at is not None:
            unload_at = datetime.fromtimestamp(self._unload_at, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        return {
            **self._worker_state,
            "pipeline": self.settings.pipeline,
            "model": key_kind(self._model),  # "image", "music", "speech" or "video"
            "engine": key_engine(self._model),  # which speech or video engine and variant (DESIGN.md §38.3, §46.6), which music model (§51), or which image model when it is not the studio's own (§52)
            "variant": self._model.split(":")[2] if key_kind(self._model) in (SPEECH, VIDEO) else None,
            "pid": self._worker.pid,
            "unload_at": unload_at,
            "idle_timeout_min": self.settings.idle_timeout_min,
            "device": self._probe.get("device"),
            "probe": self._probe.get("state"),
            "progress": self._load_progress_view(),
        }

    def _load_progress_view(self) -> Optional[dict[str, Any]]:
        """How far the load that is under way has got, or None when no load is: `phase` ("starting" until the worker has reported, then "downloading" or "loading"), `done_bytes` of the model
        in the cache, `total_bytes` to expect (None when not known), `elapsed_s`, and `after`, the model key that was unloaded to make room (DESIGN.md section 39)."""
        if self._worker_state["state"] != "loading":
            return None
        return {"phase": "starting", "done_bytes": 0, "total_bytes": None, "elapsed_s": 0.0, **(self._load_progress or {}), "after": self._load_after}

    def status(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "worker": self.worker_status(),
            # enlarge_waiting: the pictures whose Enlarge is queued behind the run that is going; the page shows "Waiting…" on them
            # order: the waiting runs in the order they will be worked on, so that a page can tell that the order changed when nothing else did (DESIGN.md section 40.5)
            "queue": {"running": self._current, "queued": self.db.count_queued(), "cap": self.settings.queue_cap,
                      "enlarge_waiting": list(self._enlarge_waiting), "order": self.db.queued_ids(), "paused": self._queue_paused},
            "memory": self.memory_status(),
        }

    def memory_status(self) -> dict[str, Any]:
        mem = sysinfo.memory() or {}
        return {**mem, "min_free_gb": self.settings.min_free_gb, "music_min_free_gb": self.settings.music_min_free_gb,
                "speech_min_free_gb": self.settings.speech_min_free_gb, "video_min_free_gb": self._video_needed_gb(self.video.engine_id()),
                "worker_rss_gb": sysinfo.process_rss_gb(self._worker.pid)}

    # ------------------------------------------------------------ image models (DESIGN.md §52)
    def _other_image_ids(self) -> list[str]:
        """The ids of the image models that are not the studio's own: each has a worker (a model key "image:<id>:") and a start-up check of its own."""
        return [model_id for model_id in self.settings.image_registry().ids() if model_id != imagemodels.DEFAULT_ID]

    def _image_key_checked(self, model_id: str) -> str:
        """The model key of an image model, checked: it must be one the registry has. Raises ModelRefused."""
        try:
            model = self.settings.image_registry().info(model_id)
        except imagemodels.UnknownImageModel as exc:
            raise ModelRefused(422, "unknown_model", str(exc)) from exc
        return model_key("image", model.id)

    def _record_image_probes(self, ids: list[str], outcomes: list[dict[str, Any]]) -> None:
        """Keep the result of each other image model's start-up check, and say in the log what failed (the page shows the same words beside the model)."""
        for model_id, outcome in zip(ids, outcomes):
            if outcome.get("ok"):
                self._image_probes[model_id] = {"state": "done", "supports": outcome.get("supports") or {}, "device": outcome.get("device"), "diffusers": outcome.get("diffusers")}
                log.info("image model %s: capability check passed (diffusers %s)", model_id, outcome.get("diffusers"))
            else:
                error = outcome.get("error") or {}
                self._image_probes[model_id] = {"state": "failed", "error": error}
                log.warning("image model %s: %s", model_id, error.get("message"))

    def image_models_status(self) -> dict[str, Any]:
        """What the Images tab needs to know of each image model (DESIGN.md §52.6): who it is, its licence, its sizes, steps and guidance (so that the form's limits are the model's), what it
        can do (Edit, a negative prompt, a see-through background), and whether its start-up check passed here (`available`, with the reason and the hint when it did not). Qwen-Image 2.1 is
        first and is the default. `problems` are the manifests that could not be read, each with why, so that a typo is seen on the page and not only in the log."""
        registry = self.settings.image_registry()
        out = []
        for model in registry.models.values():
            probe = self._probe if model.is_default else (self._image_probes.get(model.id) or {"state": "pending"})
            error = probe.get("error") or {}
            out.append({
                "id": model.id, "name": model.name, "default": model.is_default, "source": model.source, "file": model.file, "repo": model.repo, "model": self.model_id_for(model_key("image", model.id)),
                "licence": model.licence, "licence_url": model.licence_url, "gated": model.gated, "size_gb": model.size_gb, "notes": model.notes,
                "aspect_ratios": {name: list(size) for name, size in model.aspect_ratios.items()}, "default_aspect": model.default_aspect,
                "size": {"min": model.size_min, "max": model.size_max, "multiple": model.size_multiple, "max_pixels": model.max_pixels},
                "steps": {"min": model.steps[0], "max": model.steps[1], "default": model.steps[2]},
                "guidance": None if model.guidance is None else {"min": model.guidance[1], "max": model.guidance[2], "default": model.guidance[3]},
                "negative_prompt": model.negative_prompt, "edit": model.edit, "transparent": model.transparent,
                "available": probe.get("state") == "done", "state": probe.get("state"), "reason": error.get("message"), "hint": error.get("hint"),
            })
        return {"default": imagemodels.DEFAULT_ID, "folder": str(self.settings.image_models_folder), "models": out,
                "problems": [{"file": file, "message": message} for file, message in registry.problems]}

    async def recheck_image_models(self) -> dict[str, Any]:
        """Read the manifests again and run the start-up check of every other image model again (the Images tab's Look again, DESIGN.md §52.8): what a person does after dropping a new
        manifest into the folder or after installing a newer diffusers. No weights are loaded, so it is allowed at any time. Returns the new `image_models_status`."""
        imagemodels.forget()
        ids = self._other_image_ids()
        self._image_probes = {model_id: {"state": "running"} for model_id in ids}
        self.publish_capabilities()
        outcomes = await asyncio.gather(*(self._probe_subprocess(model_key("image", model_id)) for model_id in ids))
        self._record_image_probes(ids, list(outcomes))
        self.publish_capabilities()
        return self.image_models_status()

    def _music_key(self, model_id: Optional[str] = None) -> str:
        """The model key of a music model ("music:<id>:"); no id is the studio's default model (`STUDIO_MUSIC_DEFAULT`). Raises music_models.UnknownMusicModel."""
        return model_key(MUSIC, music_models.info(model_id or self.settings.music_default).id)

    def music_models_status(self) -> list[dict[str, Any]]:
        """What the page needs to know of each music model (DESIGN.md §51.3): who it is, what it can do (so the page shows only the fields it takes: lyrics, the length, the steps), and whether
        its start-up check passed here (`available`, with the reason and the hint when it did not). The limits are the model's, lowered to the person's own `STUDIO_MUSIC_MAX_SECONDS`."""
        out = []
        for model in music_models.MODELS:
            probe = self._music_probes.get(model.id) or {"state": "pending"}
            error = probe.get("error") or {}
            problem = self._music_layout_problem(model)  # (a model whose folder is not ready: its own words, and the model is not offered until it is)
            longest = music_models.max_seconds_for(model, self.settings.music_max_seconds)
            out.append({
                "id": model.id, "name": model.name, "url": model.url, "licence": model.licence, "gated": model.gated, "lyrics": model.lyrics, "exact_length": model.exact_length, "compose": model.compose,
                "description": model.description, "model": self.model_id_for(self._music_key(model.id)),
                "duration": {"min": P.MUSIC_DURATION_MIN, "max": longest, "default": min(P.MUSIC_DEFAULT_SECONDS, longest)},
                "steps": {"min": model.steps[0], "max": model.steps[1], "default": model.steps[2]},
                "available": probe.get("state") == "done" and problem is None, "state": probe.get("state"),
                "reason": problem[0] if problem else error.get("message"), "hint": problem[1] if problem else error.get("hint"),
            })
        return out

    def _music_layout_problem(self, model: Any) -> Optional[tuple[str, str]]:
        """Why a music model's folder cannot be loaded (`musicmodels.layout_problem`), as (reason, what to do), or None. Looked at each time it is asked, so that a conversion that finishes
        turns the model on without a restart. The fake pipeline has no folders, so it is never judged."""
        if self.settings.pipeline == "fake":
            return None
        return music_models.layout_problem(model, self.settings.music_repo_for(model.id))

    def music_status(self) -> dict[str, Any]:
        """Whether music can be made here (DESIGN.md §26.3, §51.3): **at least one** music model's start-up check passed. `available`, `state`, `reason` and `hint` are the Music tab's as a
        whole (the default model's own words when none passed), and `models` is each model's own."""
        models = self.music_models_status()
        default = next(item for item in models if item["id"] == self.settings.music_default)
        usable = [item for item in models if item["available"]]
        states = {item["state"] for item in models}
        state = "done" if usable else "running" if "running" in states else "pending" if "pending" in states else "failed"
        speaking = usable[0] if usable else default
        return {
            "available": bool(usable),
            "state": state,
            "reason": None if usable else speaking["reason"],
            "hint": None if usable else speaking["hint"],
            "default": self.settings.music_default if default["available"] or not usable else usable[0]["id"],
            "models": models,
        }

    def _music_key_checked(self, model_id: str = "") -> str:
        """The model key of a music model that can be loaded, or ModelRefused (422 for a name that is not a model, 409 for one whose start-up check failed)."""
        try:
            key = self._music_key(model_id)
        except music_models.UnknownMusicModel as exc:
            raise ModelRefused(422, "unknown_model", str(exc)) from exc
        problem = self.music_model_check(model_id)
        if problem is not None:
            raise ModelRefused(409, "engine_unavailable", problem[0], problem[1])
        return key

    def music_model_check(self, model_id: Optional[str]) -> Optional[tuple[str, Optional[str]]]:
        """Why a music model cannot be used right now, as (the reason, a hint), or None when it can. A model whose start-up check has not finished is let through (it is checked again when it loads)."""
        chosen = music_models.info(model_id or self.settings.music_default)
        problem = self._music_layout_problem(chosen)
        if problem is not None:
            return (f"{chosen.name} can't run here: {problem[0]}", problem[1])  # (the same form as a failed start-up check's)
        probe = self._music_probes.get(chosen.id) or {"state": "pending"}
        if probe.get("state") == "failed":
            error = probe.get("error") or {}
            return (f"{chosen.name} can't run here: {error.get('message') or 'its start-up check failed.'}", error.get("hint"))
        return None

    def speech_status(self) -> dict[str, Any]:
        """Whether the Speech tab can work here, and what each engine says (DESIGN.md §38.3): `capabilities.speech`. An engine is *checking* until its
        start-up check has run, *ready* when it passed, *not_installed* when a library or file it needs is missing, *error* for any other failure, and
        *needs_memory* when it would run but there is not enough free memory at this moment. The tab is available when at least one engine is usable."""
        engines: list[dict[str, Any]] = []
        for engine_id in speech_registry.engine_ids(self.settings.pipeline, self.settings.speech_engines):
            try:
                described = speech_registry.info(engine_id).as_dict()
            except PipelineError as exc:  # its module could not even be imported
                engines.append({"id": engine_id, "title": engine_id, "state": "not_installed", "reason": exc.message, "hint": exc.hint})
                continue
            probe = self._speech_probes.get(engine_id) or {"state": "checking"}
            error = probe.get("error") or {}
            state = {"done": "ready", "checking": "checking"}.get(probe.get("state", ""), "not_installed" if error.get("kind") == "unavailable" else "error")
            reason, hint = error.get("message"), error.get("hint")
            if state == "ready":
                short = self._memory_shortfall(model_key(SPEECH, engine_id, described["preset_variant"]))
                if short:
                    state, reason, hint = "needs_memory", short, self._memory_hint()
            engines.append({**described, "state": state, "reason": reason, "hint": hint})
        usable = any(e["state"] in ("ready", "needs_memory") for e in engines)
        reason = None if usable else ("The speech engines are still being checked." if any(e["state"] == "checking" for e in engines)
                                      else "No speech engine can run here." if engines else "No speech engine is switched on.")
        # whether the audiobook (M4B) file can be made here, and why not if it cannot (DESIGN.md §44.4): ffmpeg is looked at once and the answer kept, so this costs nothing
        return {"available": usable, "reason": reason, "hint": None if usable else "Each engine's own reason is below.", "engines": engines,
                "audiobook": self.speech.audiobooks.tools().as_dict()}

    def video_status(self) -> dict[str, Any]:
        """Whether the Video tab can work here, and everything the page needs to describe it (DESIGN.md §46.10): `capabilities.video`. The engine's own start-up check decides
        whether a clip can be made; the licence the person has acknowledged and the free memory right now are told beside it, since the page answers them differently (the licence
        panel, a line under the form)."""
        engine = self.video.engine_id()
        probe = self._video_probes.get(engine) or {"state": "checking"}
        short = self._memory_shortfall(model_key(VIDEO, engine, self.video.info().default_variant)) if probe.get("state") == "done" else None
        return self.video.status(probe, short)

    def vector_status(self) -> dict[str, Any]:
        """Whether the Vector tab can work here (DESIGN.md §31.12.7): `capabilities.vector`, as `music_status` is for music. It needs both halves: the
        libraries of the clean-up must import (`vector.available`), and the image pipeline must be able to draw (its start-up check passed). The
        libraries are named first when they are what is missing, because that is the one a person can fix."""
        usable, reason, hint = vector_mod.available()
        if not usable:
            return {"available": False, "reason": reason, "hint": hint}
        state = self._probe.get("state")
        if state == "done":
            return {"available": True, "reason": None, "hint": None}
        if state == "failed":  # the image model's own explanation: the tab cannot draw without it
            error = self._probe.get("error") or {}
            return {"available": False, "reason": error.get("message") or "The image model cannot run here.", "hint": error.get("hint")}
        return {"available": False, "reason": "The image model's start-up check has not finished yet.", "hint": "Try again in a moment."}

    def modes(self) -> list[str]:
        return ["generate", *(["edit"] if self.supports().get("edit") else []), *(["music"] if self.music_status()["available"] else []),
                *(["vector"] if self.vector_status()["available"] else []), *(["speech"] if self.speech_status()["available"] else []),
                *(["video"] if self.video_status()["available"] else [])]

    def supports(self) -> dict[str, bool]:
        found = self._supports_found()
        if "edit" in found:  # a list of images can go wherever one can; the Spark test confirms it (DESIGN.md §21.6)
            found["multi_image"] = bool(found["edit"])
        return found

    def _supports_found(self) -> dict[str, bool]:
        if self._worker_info and isinstance(self._worker_info.get("supports"), dict):
            return dict(self._worker_info["supports"])
        if isinstance(self._probe.get("supports"), dict):
            return dict(self._probe["supports"])
        if self.settings.pipeline == "fake":
            from .pipelines.fake import FakePipeline

            return dict(FakePipeline.SUPPORTS)
        return {}  # the real pipeline reports what it supports once loaded (M2)

    def queue_positions(self) -> dict[str, int]:
        return {run_id: i + 1 for i, run_id in enumerate(self.db.queued_ids())}

    # What the Queue panel says of a run, by its `mode`: which model it needs is what a person reordering wants to see (DESIGN.md section 40.4). A drawing is made with the
    # image model but is called a drawing, as its tab is.
    _QUEUE_KINDS = {"generate": "image", "edit": "image", "music": "music", "vector": "vector", "speech": "speech", "video": "video"}

    def _queue_item(self, row: sqlite3.Row, position: Optional[int]) -> dict[str, Any]:
        """One line of the Queue panel: the run's id, its `kind` (image, music, vector, speech, or voice for a sample or a new voice, which no card shows), a `title` of at
        most 80 characters, whether it is a `draft`, whether it is `movable` (waiting and never started), and its `position` in the queue (None for the run that is going)."""
        options = json.loads(row["options_json"]) if row["options_json"] else {}
        hidden = bool(row["hidden"])
        if hidden:  # a voice sample or a voice being designed (section 38): no card, so its own words
            label = " ".join(str(options.get("label") or "").split())
            title = (f"New voice: {label}" if options.get("task") == "design" else f"Sample: {label}" if label else "Voice sample")[:80]
        else:
            title = " ".join((row["prompt"] or "").split())
            title = title if len(title) <= 80 else title[:79].rstrip() + "…"
        return {"id": row["id"], "kind": "voice" if hidden else self._QUEUE_KINDS.get(row["mode"], "image"), "title": title or "(no words)",
                "draft": bool(options.get("draft")) and not hidden, "movable": position is not None and row["started_at"] is None, "position": position}

    def _history(self) -> list[Finished]:
        """The jobs made here, newest first, as the estimates are worked out from them (DESIGN.md section 47.4)."""
        found = []
        for row in self.db.finished_timings():
            try:
                took = (parse_ts(row["finished_at"]) - parse_ts(row["started_at"])).total_seconds()
                options = json.loads(row["options_json"]) if row["options_json"] else {}
            except (KeyError, TypeError, ValueError):
                continue
            if took > 0:
                found.append(Finished(row["mode"], row["model_id"], row["steps"] or 0, row["width"] or 0, row["height"] or 0, row["num_images"] or 1, options, took))
        return found

    def _estimate_of(self, row: sqlite3.Row, history: list[Finished], clip_table: Optional[dict[str, Any]]) -> Optional[float]:
        """About how many seconds this job will be busy, or None (`queueplan.estimate_run`). A clip is worked out by the video engine's rule, at the size the program makes."""
        options = json.loads(row["options_json"]) if row["options_json"] else {}

        def clip(opts: Any) -> Optional[float]:
            if clip_table is None:
                return None
            try:
                width, height = self.video.info().make_size(int(opts["width"]), int(opts["height"]))
                found = estimate_clip(clip_table, float(opts["seconds"]), width, height, float(opts.get("fps") or 24))
            except (KeyError, TypeError, ValueError):
                return None
            return None if found is None else found[0]

        job = Waiting(row["id"], row["mode"], row["model_id"] or "", row["steps"] or 0, row["width"] or 0, row["height"] or 0, row["num_images"] or 1, options, bool(row["hidden"]))
        return estimate_run(job, history, music_default_seconds=float(P.MUSIC_DEFAULT_SECONDS), video=clip)

    def _loaded_key(self) -> Optional[str]:
        """The model key of the worker that is in memory, or None."""
        return self._model if self._worker.alive() else None

    def queue_listing(self) -> dict[str, Any]:
        """The run that is going and the waiting runs in order, for the Queue panel (`GET /api/queue`, DESIGN.md section 40.4), with what 1.28 adds (section 47.3): for each job how long it
        should take (`estimate_s`, None when nothing made here says), for a waiting job when it should be done (`eta_s`, seconds from now, None from the first job with no estimate)
        and whether it needs a different model from the job before it (`model_change`), and for the line `paused`, `total_s` and `model_changes`."""
        running = self.db.get_run(self._current) if self._current else None
        going = running is not None and running["status"] == "running"
        rows = self.db.queue_rows()
        history = self._history()
        wants_clips = going and running["mode"] == VIDEO or any(row["mode"] == VIDEO for row in rows)
        clip_table = video_limits(self.settings, self.video.info(), self.video.timings())["estimate"] if wants_clips else None
        running_item: Optional[dict[str, Any]] = None
        running_remaining: Optional[float] = None
        running_key: Optional[str] = None
        if going:
            estimate = self._estimate_of(running, history, clip_table)
            elapsed = max(0.0, time.time() - parse_ts(running["started_at"]).timestamp()) if running["started_at"] else 0.0
            running_remaining = None if estimate is None else round(max(0.0, estimate - elapsed), 1)
            running_key = self._kind_of(running)
            running_item = {**self._queue_item(running, None), "estimate_s": None if estimate is None else round(estimate, 1), "elapsed_s": round(elapsed, 1), "remaining_s": running_remaining}
        slots = [Slot(row["id"], self._kind_of(row), self._estimate_of(row, history, clip_table)) for row in rows]
        plan = schedule(slots, running_remaining_s=running_remaining, running_key=running_key, loaded_key=self._loaded_key())
        queued = []
        for place, (row, slot, timing) in enumerate(zip(rows, slots, plan["jobs"]), 1):
            queued.append({**self._queue_item(row, place), "estimate_s": None if slot.estimate_s is None else round(slot.estimate_s, 1), "eta_s": timing["eta_s"], "model_change": timing["model_change"]})
        return {"running": running_item, "queued": queued, "cap": self.settings.queue_cap, "paused": self._queue_paused, "total_s": plan["total_s"], "model_changes": plan["model_changes"]}

    # ------------------------------------------------------------ Pause, Run next and grouping by model (DESIGN.md section 47)
    def set_queue_paused(self, paused: bool) -> None:
        """Pause or resume the queue (section 47.5). Paused, the job that is going finishes and nothing new is started; jobs can still be added, moved and canceled, and wait. Kept in the
        database, so that a restart keeps it. Every open page is told."""
        if paused == self._queue_paused:
            return
        self._queue_paused = paused
        self.db.meta_set(QUEUE_PAUSED_KEY, "1" if paused else None)
        log.info("the queue is %s", "paused" if paused else "resumed")
        self._publish_queue()
        self._wakeup.set()  # the loop looks again: a resume starts the next job, and a pause lets an idle loop start its idle clock

    async def run_next(self, run_id: str) -> None:
        """Put a waiting run at the front of the line (section 47.6). Raises `QueueMoveRefused`."""
        outcome = await asyncio.to_thread(self.db.run_next, run_id)
        if outcome == "not_found":
            raise QueueMoveRefused(404, "not_found", "Run not found.")
        if outcome == "not_movable":
            raise QueueMoveRefused(409, "not_movable", "This job has already started or finished, so it can no longer be moved.")
        self._publish_queue()

    def _current_model_key(self) -> Optional[str]:
        """The model the next job would find in memory: the one the job that is going needs, else the one that is loaded."""
        running = self.db.get_run(self._current) if self._current else None
        return self._kind_of(running) if running is not None and running["status"] == "running" else self._loaded_key()

    async def group_queue(self) -> dict[str, Any]:
        """Put the waiting jobs that need the same model next to each other (section 47.7). Returns what was done: `changed`, the model changes `before` and `after`, and the order the
        line had (`previous_order`), which `set_queue_order` puts back. Raises `QueueMoveRefused` when the queue changed while this was working."""
        rows = await asyncio.to_thread(self.db.queue_rows)
        order = [(row["id"], self._kind_of(row), row["started_at"] is None) for row in rows]
        current = self._current_model_key()
        ids = [item[0] for item in order]
        keys = {item[0]: item[1] for item in order}
        grouped = group_by_model(order, current)
        before, after = count_model_changes([keys[i] for i in ids], current), count_model_changes([keys[i] for i in grouped], current)
        if grouped != ids:
            await self.set_queue_order(grouped)
        return {"changed": grouped != ids, "before": before, "after": after, "previous_order": ids}

    async def set_queue_order(self, ids: list[str]) -> None:
        """Make the waiting jobs run in exactly this order (section 47.7: the way back from grouping). Raises `QueueMoveRefused`: 409 `queue_changed` when these are not the jobs that
        are waiting now, 409 `not_movable` when it would move a job that has started."""
        outcome = await asyncio.to_thread(self.db.set_queue_order, ids)
        if outcome == "queue_changed":
            raise QueueMoveRefused(409, "queue_changed", "The queue has changed since you looked: a job arrived, started or was canceled. Look again.")
        if outcome == "not_movable":
            raise QueueMoveRefused(409, "not_movable", "A job that has started cannot be moved.")
        self._publish_queue()

    async def move_queued(self, run_id: str, before: Optional[str], after: Optional[str]) -> None:
        """Put a waiting run before or after another (DESIGN.md section 40.2), and tell every open page. Raises `QueueMoveRefused`."""
        outcome = await asyncio.to_thread(self.db.move_queued, run_id, before, after)
        if outcome == "not_found":
            raise QueueMoveRefused(404, "not_found", "Run not found.")
        if outcome == "not_movable":
            raise QueueMoveRefused(409, "not_movable", "This job has already started or finished, so it can no longer be moved.")
        if outcome == "target_gone":
            raise QueueMoveRefused(409, "queue_changed", "The job you dropped it next to is no longer waiting. The queue has changed; look again.")
        if outcome != "ok":
            raise QueueMoveRefused(422, "invalid", "Say which waiting job to put it before or after, and not itself.")
        self._publish_queue()

    def payloads(self, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        ids = [r["id"] for r in rows]
        images, inputs, tracks = self.db.images_for_runs(ids), self.db.inputs_for_runs(ids), self.db.tracks_for_runs(ids)
        vectors = self.db.vectors_for_runs(ids)
        binned_images, binned_tracks = self.db.binned_images_for_runs(ids), self.db.binned_tracks_for_runs(ids)  # the pictures in the bin (§33.3)
        binned_vectors = self.db.binned_vectors_for_runs(ids)  # and the versions (§35.4)
        positions = self.queue_positions() if any(r["status"] == "queued" for r in rows) else {}
        every_picture = [row for run_id in ids for row in (*images[run_id], *binned_images[run_id], *inputs[run_id])]
        four_k = self._four_k_files(every_picture)
        masters = self._master_files(every_picture)  # the pictures that have a TIFF master beside their preview (DESIGN.md §49.4)
        prompt_refs = self.db.prompt_refs_for_runs(rows)  # the saved prompt each run was made from, if any (§37.3 rule 3)
        variation_refs = self.db.variation_refs_for_runs(rows)  # the run each was made More like this of, if any (§43.4)
        variation_counts = self.db.variation_counts_for_runs(ids)  # and how many variations each has
        readings = self.speech.readings(rows)  # a Speech run's parts, and how far each has got (§38.9)
        tags, notes = self.db.tags_for_runs(ids), self.db.notes_for_runs(ids)  # the person's own words about each run (§45.7)
        clips = self.video.store.videos_for_runs([r["id"] for r in rows if r["mode"] == VIDEO])  # a clip's file facts and its segments (§46.10)
        segments = self.video.store.segments_for_runs(list(clips))
        return [
            run_payload(r, images[r["id"]], self._progress.get(r["id"]), positions.get(r["id"]),
                        r["id"] in self._cancel_requested, self.expires_at(r), inputs[r["id"]], tracks[r["id"]], four_k, self.purge_at(r),
                        binned_images[r["id"]], binned_tracks[r["id"]], self.settings.bin_days, vectors[r["id"]], binned_vectors[r["id"]], prompt_refs.get(r["id"]),
                        readings.get(r["id"]), variation_refs.get(r["id"]), variation_counts.get(r["id"], 0), tags[r["id"]], notes.get(r["id"], ""),
                        clips.get(r["id"]), segments.get(r["id"]), masters)
            for r in rows
        ]

    def _master_files(self, rows: list[sqlite3.Row]) -> dict[str, dict[str, Any]]:
        """The TIFF master of each picture that has one: its size in bytes (the file's existence is the whole record, as for a 4K copy). A file stat for each picture of a page of history is
        cheap; the TIFF itself is never opened here."""
        found: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                path = self.storage.master_path(row["path"])
                if path.is_file():
                    found[row["id"]] = {"bytes": path.stat().st_size}
            except (OSError, StorageError):
                pass
        return found

    def _four_k_files(self, rows: list[sqlite3.Row]) -> dict[str, dict[str, Any]]:
        """The 4K copy of each picture that has one (DESIGN.md §27.3, §28.2): its file's size in bytes, its width and height read
        from the file's header, and how it was made (`model` for an Enlarge copy, which is the better one and wins, else `resize`).
        The file's existence is the whole record, there is no database row. Every picture is looked for, not only the ones the
        rule offers now, so a copy made under an earlier rule is still shown."""
        found: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                for method, path in (("model", self.storage.enlarged_path(row["path"])), ("resize", self.storage.four_k_path(row["path"]))):
                    size = fourk.file_size(path)
                    if size is not None:
                        found[row["id"]] = {"bytes": path.stat().st_size, "width": size[0], "height": size[1], "method": method}
                        break
            except (OSError, StorageError):
                pass
        return found

    def expires_at(self, row: sqlite3.Row) -> Optional[str]:
        """When the run will be deleted, or None if it never will be (kept, still pending, or expiry off)."""
        days = self.settings.retention_days
        # no expiry for: expiry off, kept runs, runs that have not finished, and runs in the bin (the bin has its own clock, `purge_at`)
        if days <= 0 or row["pinned"] or row["status"] not in FINISHED or row["deleted_at"]:
            return None
        return format_ts(parse_ts(row["restored_at"] or row["created_at"]) + timedelta(days=days))  # from the later of the two (§30.4)

    def purge_at(self, row: sqlite3.Row) -> Optional[str]:
        """When a run in the bin will be deleted for good, or None if it is not in the bin (DESIGN.md §30.2)."""
        return purge_time(row["deleted_at"], self.settings.bin_days)

    def payload(self, run_id: str) -> Optional[dict[str, Any]]:
        row = self.db.get_run(run_id)
        return None if row is None else self.payloads([row])[0]

    # ------------------------------------------------------------ commands
    async def submit(self, run: ResolvedRun) -> dict[str, Any]:
        """Queue a run. An edit first claims its inputs: each is *copied* into a folder the run owns (so the
        original can be deleted without breaking it), and staged uploads are consumed. All of it happens in one
        database transaction; if the queue is full or an upload was taken meanwhile, nothing is left behind."""
        run_id = secrets.token_hex(16)
        width, height = run.width, run.height
        owned: list[dict[str, Any]] = []
        claims: list[str] = []
        filed_in, keep = self._check_prompt_ref(run)
        family_id, variation_json = self._check_variation(run)
        if run.mode == "music":  # the model this run is for must be one that can run here (its start-up check failed: say why, at the field, with nothing queued)
            problem = self.music_model_check(run.music_model)
            if problem is not None:
                raise RunRequestError([(("options", "music_model"), problem[0] + (f" {problem[1]}" if problem[1] else ""))])
        if run.mode == "edit" or (run.mode == "video" and run.inputs):  # an edit's pictures, or a clip's start picture: copied into a folder the run owns
            sources, problems = inputs_mod.resolve_refs(self.db, self.storage, list(run.inputs))
            if problems:
                raise RunRequestError(problems)
            window_size = None
            if run.local_edit is not None:  # the mask is read now: a mask of another shape or with nothing marked is told at once, not after a wait in the queue (DESIGN.md §48.4)
                problems = await asyncio.to_thread(self._check_local_edit, run, sources)
                if problems:
                    raise RunRequestError(problems)
                window_size = await asyncio.to_thread(self._window_size, run, sources)  # a big TIFF is edited through a window of it, and the model's size follows the window (§49.3)
            if run.mode == "edit":
                width, height = self._shape_for(run, sources, window_size)
            try:
                owned = await asyncio.to_thread(inputs_mod.copy_inputs, self.storage, run_id, sources)
            except inputs_mod.InputFileMissing as gone:
                raise RunRequestError([(("input_images", gone.position - 1),
                                        f"Image {gone.position}: the image file is missing on the server. Add it again.")])
            except OSError as exc:
                raise InputStorageError(f"The images could not be copied for this run: {exc.strerror or exc}") from exc
            claims = [src.row["id"] for src in sources if src.staged]
        row = {
            "id": run_id,
            "created_at": utcnow(),
            "status": "queued",
            "mode": run.mode,
            "prompt": run.prompt,
            "effective_prompt": run.effective_prompt,
            "negative_prompt": run.negative_prompt,
            "transparent": int(run.transparent),
            "width": width,
            "height": height,
            "steps": run.steps,
            "cfg_scale": run.cfg_scale,
            "seed": run.seed,
            "num_images": run.num_images,
            "model_id": self.model_id_for(model_key(VIDEO, run.video.engine, run.video.variant) if run.video else self._music_key(run.music_model) if run.mode == "music" else model_key("image", run.image_model)),
            "options_json": json.dumps(run.options_snapshot()),
            "lyrics": run.lyrics,
        }
        if variation_json is not None:  # made with More like this (§43.4): where it came from, and the family it belongs to
            row["variation_json"], row["family_id"] = variation_json, family_id
        if run.prompt_ref is not None:
            row["prompt_id"], row["prompt_version"] = run.prompt_ref.prompt_id, run.prompt_ref.version
            if filed_in is not None:  # made from a prompt that is in a project: filed there, and so kept (rule 4); a quick try is neither
                row["project_id"], row["pinned"] = filed_in, int(keep)
        try:
            outcome = self.db.insert_run(row, self.settings.queue_cap, owned, claims)
        except BaseException:
            if owned:
                await asyncio.to_thread(self.storage.delete_run_files, run_id)
            raise
        if outcome != "ok":
            if owned:
                await asyncio.to_thread(self.storage.delete_run_files, run_id)  # the staged uploads stay, for another try
            if outcome == "full":
                raise QueueFull(f"The queue is full ({self.settings.queue_cap} jobs waiting). Try again when one finishes.")
            taken = outcome.split(":", 1)[1]
            raise RunRequestError([
                (("input_images", src.position - 1),
                 f"Image {src.position}: that upload was already used, or has expired. Add the image again.")
                for src in sources if src.row["id"] == taken
            ])
        for upload_id in dict.fromkeys(claims):  # the run has its own copies now
            try:
                await asyncio.to_thread(self.storage.delete_staged_files, upload_id)
            except OSError:  # the run exists and is queued; a file that can't be removed now is swept up later
                log.warning("could not remove the staged file of upload %s", upload_id, exc_info=True)
        payload = self.payload(run_id)
        assert payload is not None
        self.bus.publish("run.created", payload)
        self._publish_family_of(family_id)  # the first run of its family has one more variation to show (§43.4)
        if filed_in is not None:
            self._publish_projects()  # a project now holds one more
        self._publish_queue()
        self._wakeup.set()
        return payload

    def check_video_request(self, run: ResolvedRun) -> None:
        """What is checked before a clip is queued (DESIGN.md §46.10): the licence has been acknowledged and the video program can run here (409), and the disk has room for the clip
        (507). Raises `VideoRefused`. Memory is not here: it is the run's to fail (§46.8), when its turn comes and the other models have made room."""
        assert run.video is not None
        self.video.check_ready(self._video_probes.get(run.video.engine) or {"state": "checking"})
        self.video.check_disk(run.video.width, run.video.height, run.video.seconds)

    async def submit_reading(self, spec: ReadingSpec) -> dict[str, Any]:
        """Queue a reading (DESIGN.md §38.6 items 2 and 3): the request is checked and cut into pieces, and the reading, its parts and its pieces are stored
        in one transaction as ONE entry in the queue. Raises ReadingRefused or QueueFull."""
        engines = {e["id"]: e for e in self.speech_status()["engines"]}
        built = await asyncio.to_thread(self.speech.build, spec, engines)  # cutting a book into pieces takes a moment: not on the event loop
        outcome = await asyncio.to_thread(self.speech.store.insert_reading, built.run, built.parts, built.pieces, self.settings.queue_cap)
        if outcome != "ok":
            raise QueueFull(f"The queue is full ({self.settings.queue_cap} jobs waiting). Try again when one finishes.")
        payload = self.payload(built.run["id"])
        assert payload is not None
        self.bus.publish("run.created", payload)
        self._publish_queue()
        self._wakeup.set()
        return payload

    async def continue_reading(self, run_id: str) -> dict[str, Any]:
        """Continue (after a Cancel) or Retry (after a failure) a reading: it is queued again from the first piece not made (DESIGN.md §38.6 items 5 and 6).
        Raises RunNotFound, RunConflict or QueueFull."""
        if self.speech.store.reading(run_id) is None:
            raise RunNotFound(run_id)
        outcome = self.db.restart_run(run_id, self.settings.queue_cap)
        if outcome == "not_found":
            raise RunNotFound(run_id)
        if outcome == "not_restartable":
            raise RunConflict("A reading can be continued only after it was canceled or failed.")
        if outcome == "full":
            raise QueueFull(f"The queue is full ({self.settings.queue_cap} jobs waiting). Try again when one finishes.")
        self._publish_run(run_id)
        self._publish_queue()
        self._wakeup.set()
        payload = self.payload(run_id)
        assert payload is not None
        return payload

    def _check_prompt_ref(self, run: ResolvedRun) -> tuple[Optional[str], bool]:
        """A run made from a saved prompt (DESIGN.md §37.4): the prompt must be there and not in the bin (404, 409) and so must the version (422). Returns the project the run
        is filed in, and whether it is kept: the prompt's project and yes, unless it is a quick try (a draft), which is linked to the prompt but neither filed nor kept (rule 4)."""
        ref = run.prompt_ref
        if ref is None:
            return None, False
        prompt = self.db.read_one("SELECT project_id, deleted_at FROM prompts WHERE id=?", (ref.prompt_id,))
        if prompt is None:
            raise PromptRefRefused(404, "prompt_not_found", "That prompt doesn't exist.")
        if prompt["deleted_at"] is not None:
            raise PromptRefRefused(409, "prompt_in_bin", "That prompt is in the bin. Restore it first.")
        if self.db.read_one("SELECT 1 FROM prompt_versions WHERE prompt_id=? AND n=?", (ref.prompt_id, ref.version)) is None:
            raise RunRequestError([(("prompt_ref", "version"), f"That prompt has no version {ref.version}.")])
        return (None, False) if run.draft else (prompt["project_id"], True)

    def _check_variation(self, run: ResolvedRun) -> tuple[Optional[str], Optional[str]]:
        """A run made with More like this (DESIGN.md §43.6): the run it is More like this of must be there (404) and not in the bin (409), must be a picture run, and the picture
        it names, if one, must be one of its pictures (422). Returns the family the new run belongs to (the source's own family, or the source itself when it is the first
        of one) and the link as it is stored, or (None, None) for a run that is not a variation. What `how` allows is checked earlier, from the request alone (`resolve_run`)."""
        link = run.variation_of
        if link is None:
            return None, None
        source = self.db.get_run(link.run_id)
        if source is None:
            raise VariationRefused(404, "variation_source_not_found", "The run to make more of is not there any more.")
        if source["deleted_at"] is not None:
            raise VariationRefused(409, "variation_source_in_bin", "That run is in the bin. Restore it first.")
        if source["mode"] not in ("generate", "edit"):
            raise RunRequestError([(("variation_of", "run_id"), "Only a picture run can have variations.")])
        if link.image_id is not None and not self.db.picture_of_run(link.run_id, link.image_id):
            raise RunRequestError([(("variation_of", "image_id"), "That picture is not one of the run's pictures.")])
        family_id = source["family_id"] or source["id"]
        return family_id, json.dumps({"run_id": link.run_id, "image_id": link.image_id, "how": link.how})

    def _check_local_edit(self, run: ResolvedRun, sources: list[inputs_mod.SourceImage]) -> list[tuple[tuple[Any, ...], str]]:
        """What is wrong with a local edit, in words for the field (DESIGN.md §48.4): the edge is wider than this picture allows, the mask is not the shape of the picture it is for, nothing is
        marked, or it is not a picture. For a big TIFF master (§49) also: the file is one the studio can edit in place (`tiffmaster.inspect_master`), it is what the page says it is, and the
        disk has room for the result, which is a whole copy of it (`InputStorageError`, 507)."""
        assert run.local_edit is not None  # (`runspec` has checked that there is exactly one mask and that the picture to edit is not it)
        base = sources[run.local_edit.base - 1]
        mask = next(src for src in sources if src.role == "mask")
        where = ("input_images", mask.position - 1)
        size = (int(base.row["width"]), int(base.row["height"]))
        master = self._master_of(base.row["path"])
        problems: list[tuple[tuple[Any, ...], str]] = []
        limit = localedit.edge_limit(size, master is not None)
        for name in ("grow", "feather"):  # (a picture's own limit: the request itself may say up to `localedit.EDGE_CAP`)
            if getattr(run.local_edit, name) > limit:
                problems.append((("options", "local_edit", name), f"Must be at most {limit} pixels for this picture."))
        if master is not None:
            try:
                info = tiffmaster.inspect_master(master)
            except tiffmaster.MasterRefused as exc:
                return problems + [(("input_images", base.position - 1), f"Image {base.position}: {exc}")]
            except OSError:
                return problems + [(("input_images", base.position - 1), f"Image {base.position}: the TIFF file could not be read.")]
            if (info.width, info.height) != size:
                return problems + [(("input_images", base.position - 1), f"Image {base.position}: the TIFF file is not the picture it was added as. Add it again.")]
            free = shutil.disk_usage(self.storage.root).free
            need = info.file_bytes * 2 + 256 * 1024 * 1024  # the result is a whole copy of the master; the rest is for the window, the preview and the database
            if free < need:
                raise InputStorageError(f"The disk has {free / 1e9:.1f} GB free; a local edit of this {info.file_bytes / 1e9:.1f} GB TIFF needs about {need / 1e9:.1f} GB (the result is a copy of it).")
        try:
            localedit.check_mask_file(self.storage.abs(mask.row["path"]), size)
        except localedit.MaskError as exc:
            problems.append((where, f"Image {mask.position} is the mask. {exc}"))
        except OSError:
            problems.append((where, f"Image {mask.position} is the mask, and it could not be read as a picture."))
        return problems

    def _master_of(self, image_rel: str) -> Optional[Path]:
        """The TIFF master of a picture (its `.tif` beside its PNG), or None for a picture that has none: existence is the state (DESIGN.md §49.4)."""
        path = self.storage.master_path(image_rel)
        return path if path.is_file() else None

    def _window_size(self, run: ResolvedRun, sources: list[inputs_mod.SourceImage]) -> Optional[tuple[int, int]]:
        """The size of the window the model works on, for a local edit of a big TIFF master (`bigedit.window_of`); None for an ordinary picture. Only called once `_check_local_edit` has passed."""
        assert run.local_edit is not None
        base = sources[run.local_edit.base - 1]
        master = self._master_of(base.row["path"])
        if master is None:
            return None
        mask = next(src for src in sources if src.role == "mask")
        window, _ = bigedit.window_of(master, tiffmaster.inspect_master(master), self.storage.abs(mask.row["path"]), run.local_edit.grow, run.local_edit.feather)
        return window.width, window.height

    @staticmethod
    def _local_edit_of(row: sqlite3.Row) -> Optional[dict[str, Any]]:
        """A run's local edit (`base`, `grow`, `feather`), or None for any other run."""
        if row["mode"] != "edit" or not row["options_json"]:
            return None
        return json.loads(row["options_json"]).get("local_edit") or None

    def _marked_path(self, run_id: str) -> Path:
        """Where the picture the model is sent for a local edit is kept: with the run's own copies of its pictures, and removed with them."""
        return self.storage.run_inputs_dir(run_id) / "marked.png"

    def _prepare_marked(self, row: sqlite3.Row, local: dict[str, Any]) -> None:
        """Make the marked picture of a local edit from the run's own copies of the picture and the mask. Raises ValueError (the run fails, in words)."""
        inputs = self.db.inputs_for_runs([row["id"]])[row["id"]]
        base = next((item for item in inputs if item["position"] == local["base"]), None)
        mask = next((item for item in inputs if item["role"] == "mask"), None)
        if base is None or mask is None:
            raise ValueError("The picture or the mask of this local edit is missing.")
        try:
            master = self._master_of(base["path"])
            if master is not None:  # a big TIFF: the model is sent the window of it, not the whole (§49.3)
                bigedit.prepare_window(master, tiffmaster.inspect_master(master), self.storage.abs(mask["path"]), int(local["grow"]), int(local["feather"]), self._marked_path(row["id"]))
            else:
                localedit.prepare_marked_file(self.storage.abs(base["path"]), self.storage.abs(mask["path"]), self._marked_path(row["id"]))
        except (OSError, localedit.MaskError, tiffmaster.MasterRefused) as exc:
            raise ValueError(f"The picture to edit could not be prepared: {exc}") from exc

    def _compose_local(self, row: sqlite3.Row, local: dict[str, Any], answer: Path) -> Optional[tiffmaster.MasterInfo]:
        """Put the model's answer back over the original through the mask (`localedit.compose_file`), so that only the marked region is the model's (DESIGN.md §48.3). For a big TIFF the answer
        goes into a copy of the master (`bigedit.compose_master`, §49.3) beside the answer file, which is replaced by the preview; returns the master's facts then, else None."""
        inputs = self.db.inputs_for_runs([row["id"]])[row["id"]]
        base = next((item for item in inputs if item["position"] == local["base"]), None)
        mask = next((item for item in inputs if item["role"] == "mask"), None)
        if base is None or mask is None:
            raise ValueError("The picture or the mask of this local edit is missing.")  # (a StopIteration raised in a thread would be a worse message)
        master = self._master_of(base["path"])
        if master is not None:
            info = tiffmaster.inspect_master(master)
            try:
                bigedit.compose_master(master, info, self.storage.abs(mask["path"]), answer, int(local["grow"]), int(local["feather"]), answer.with_suffix(".tif"), answer)
            except tiffmaster.MasterRefused as exc:
                raise ValueError(f"The TIFF could not be edited: {exc}") from exc
            return info
        localedit.compose_file(self.storage.abs(base["path"]), self.storage.abs(mask["path"]), answer, int(local["grow"]), int(local["feather"]))
        return None

    @staticmethod
    def _shape_for(run: ResolvedRun, sources: list[inputs_mod.SourceImage], window: Optional[tuple[int, int]] = None) -> tuple[Optional[int], Optional[int]]:
        """The explicit size for an edit whose Size is Auto but whose result should follow a particular image:
        the one chosen, or, when the last image is a mask (which must never set the shape), the last picture.
        Otherwise None: the pipeline sizes the result from the last image by itself. `window`, for a local edit of a big TIFF, is the shape of the part the model is sent (§49.3): the
        model's size follows it, not the whole picture's."""
        if run.width is not None:
            return run.width, run.height
        follow = run.shape_from
        if follow is None and run.local_edit is not None:  # a local edit is put back over its own picture, so the result has that picture's shape (DESIGN.md §48.4)
            follow = run.local_edit.base
        if follow is None and sources[-1].role == "mask":
            follow = max(src.position for src in sources if src.role != "mask")
        if follow is None:
            return None, None
        chosen = sources[follow - 1].row
        assert run.resolution is not None
        if window is not None and run.local_edit is not None and follow == run.local_edit.base:
            return inputs_mod.shape_dimensions(run.resolution, window[0], window[1])
        return inputs_mod.shape_dimensions(run.resolution, chosen["width"], chosen["height"])

    async def cancel(self, run_id: str) -> str:
        """Stop a run. Returns "canceled" (a queued run, stopped at once) or "canceling" (a running run,
        which stops at its next step; the worker confirms and the run becomes canceled then)."""
        row = self.db.get_run(run_id)
        if row is None:
            raise RunNotFound(run_id)
        if row["status"] == "queued" and self.db.cancel_queued(run_id, utcnow()):
            self._publish_run(run_id)
            self._publish_queue()
            return "canceled"
        row = self.db.get_run(run_id)  # re-read: it may have started in the meantime
        if row is None:
            raise RunNotFound(run_id)
        if row["status"] != "running" or self._current != run_id:
            raise RunConflict("This run has already finished.")
        newly = run_id not in self._cancel_requested
        self._cancel_requested.add(run_id)
        if newly:
            log.info("cancel requested for %s", run_id)
            self._publish_run(run_id)
        # In the trace stage of a vector run the model is idle and the clean-up is a process of its own: stop it at once. (In the draw stage the
        # worker is told below, as for any run.) The trace loop sees the request and ends the run as canceled.
        proc = self._tracing
        if proc is not None and proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        # A worker that has gone away is handled by its exit event, which fails the run.
        with suppress(WorkerGone, OSError):
            await self._worker.send({"cmd": "cancel", "run_id": run_id})
        return "canceling"

    async def set_pinned(self, run_id: str, pinned: bool) -> None:
        """Keep a run, or stop keeping it. A run that is in a project stays kept, so stopping is refused with `RunConflict` (DESIGN.md §32.3)."""
        result = self.db.set_pinned(run_id, pinned)
        if result == "not_found":
            raise RunNotFound(run_id)
        if result == "locked":
            raise RunConflict("This run is in a project, so it stays kept. Take it out of the project first.")
        if result == "always_kept":
            raise RunAlwaysKept("A reading is always kept: it never expires, so there is no Keep to turn off.")
        self._publish_run(run_id)

    # ------------------------------------------------------------ tags and notes (DESIGN.md §45)
    async def set_tags(self, run_id: str, tags: list[str]) -> None:
        """Replace a run's tags (already cleaned and counted by the route). `RunNotFound` for a run that is not there, `RunConflict` for one in the bin (it only reads, §45.4 rule 12).
        Every open page is told the run changed, as for Keep."""
        result = await asyncio.to_thread(self.db.set_run_tags, run_id, tags)
        self._after_annotation(run_id, result)

    async def set_notes(self, run_id: str, notes: str) -> None:
        """Set a run's note, or clear it with an empty text (already cleaned and checked by the route). Raises and tells the pages as `set_tags` does."""
        result = await asyncio.to_thread(self.db.set_run_notes, run_id, notes, utcnow())
        self._after_annotation(run_id, result)

    def _after_annotation(self, run_id: str, result: str) -> None:
        if result == "not_found":
            raise RunNotFound(run_id)
        if result == "in_bin":
            raise RunConflict("This run is in the bin, which only reads. Restore it before changing its tags or its note.")
        self._publish_run(run_id)

    # ------------------------------------------------------------ projects (DESIGN.md §32)
    def list_projects(self) -> list[dict[str, Any]]:
        """Every project with its counts, A to Z."""
        return self.db.list_projects()

    async def create_project(self, name: str) -> dict[str, Any]:
        """Make a project. Raises `projects.BadProjectName` for a name that cannot be used and `ProjectNameTaken` for one that is taken."""
        name = normalize_name(name)
        project_id = secrets.token_hex(16)
        if self.db.create_project(project_id, name, utcnow()) == "taken":
            raise ProjectNameTaken(name)
        self._publish_projects()
        return self.db.list_projects(project_id)[0]

    async def rename_project(self, project_id: str, name: str) -> dict[str, Any]:
        """Rename a project (`BadProjectName`, `ProjectNameTaken` and `ProjectNotFound` as the API needs them)."""
        name = normalize_name(name)
        result = self.db.rename_project(project_id, name)
        if result == "not_found":
            raise ProjectNotFound(project_id)
        if result == "taken":
            raise ProjectNameTaken(name)
        self._publish_projects()
        return self.db.list_projects(project_id)[0]

    async def delete_project(self, project_id: str) -> int:
        """Delete a project; its runs stay, kept and in no project. Returns how many runs were taken out of it. Every open page is told that
        each of those runs changed, and that the projects changed."""
        ids = self.db.delete_project(project_id)
        if ids is None:
            raise ProjectNotFound(project_id)
        for run_id in ids:
            self._publish_run(run_id)
        self._publish_projects()
        return len(ids)

    async def file_run(self, run_id: str, project_id: str) -> None:
        """File a run in a project and keep it, or move it from the project it is in (DESIGN.md §32.3). `RunNotFound` for a run that is not
        there, `ProjectNotFound` for a project that is not, `RunConflict` for a run in the bin."""
        result = self.db.file_run(run_id, project_id)
        if result == "not_found":
            raise RunNotFound(run_id)
        if result == "no_project":
            raise ProjectNotFound(project_id)
        if result == "in_bin":
            raise RunConflict("This run is in the bin. Restore it before filing it in a project.")
        self._publish_run(run_id)
        self._publish_projects()  # the counts of two projects may have moved

    async def unfile_run(self, run_id: str, keep: bool = True) -> None:
        """Take a run out of its project; it stays kept unless `keep` is False. `RunNotFound`, or `RunConflict` if it is in no project."""
        result = self.db.unfile_run(run_id, keep)
        if result == "not_found":
            raise RunNotFound(run_id)
        if result == "not_in_project":
            raise RunConflict("This run is not in a project.")
        self._publish_run(run_id)
        self._publish_projects()

    def _refuse_for_master(self, image: sqlite3.Row) -> None:
        """Make 4K and Enlarge work from the picture's PNG, which for a picture with a TIFF master is only its preview (DESIGN.md §49.4): they are refused, in words, before any file work."""
        if self._master_of(image["path"]) is not None:
            raise fourk.NotEligible("This picture is a TIFF kept as it is, and its PNG is only a preview of it. Download the TIFF instead: it is the full picture.")

    async def make_4k(self, image_id: str) -> tuple[dict[str, Any], bool]:
        """Make the 4K copy of a result image if it has none (DESIGN.md §27). Returns the updated run and whether this
        call made the file. Raises ImageNotFound, fourk.NotEligible (before any file work, from the stored size), or
        the OSError of a full disk. Requests for one image that overlap share one build: the file is made once."""
        image = self.db.get_image(image_id)
        if image is None or image["run_id"] is None:  # an image no run owns (a staged upload) is not part of the history
            raise ImageNotFound(image_id)
        fourk.plan_4k(image["width"], image["height"])  # NotEligible, with the reason, before touching any file
        self._refuse_for_master(image)
        build = self._making_4k.get(image_id)
        first = build is None
        if build is None:
            build = asyncio.ensure_future(asyncio.to_thread(self._build_4k, image))
            self._making_4k[image_id] = build
            # Whoever asked first may go away (a closed tab) while the thread still runs; its outcome is still collected.
            build.add_done_callback(lambda done: (self._making_4k.pop(image_id, None), done.cancelled() or done.exception()))
        made = await asyncio.shield(build)
        if first and made:
            self._publish_run(image["run_id"])  # other open pages show Download 4K
        payload = self.payload(image["run_id"])
        if payload is None:  # the run was deleted while the file was being made
            raise ImageNotFound(image_id)
        return payload, first and made

    def _build_4k(self, image: sqlite3.Row) -> bool:
        """In a thread: make the file unless it is already there. True if it was made now."""
        try:
            source, target = self.storage.abs(image["path"]), self.storage.four_k_path(image["path"])
        except StorageError as exc:
            raise ImageNotFound(image["id"]) from exc
        if fourk.file_size(target) is not None:  # there already, and a real PNG (a damaged leftover is made again)
            return False
        if fourk.file_size(self.storage.enlarged_path(image["path"])) is not None:  # the better copy is there: no plain one beside it
            return False
        try:
            fourk.make_4k(source, target)
        except FileNotFoundError as exc:  # the original is gone: its run was deleted under us
            raise ImageNotFound(image["id"]) from exc
        return True

    def upscaler_status(self) -> dict[str, Any]:
        """Whether Enlarge can run, and if not why and what to do (DESIGN.md §28.3): `capabilities.upscaler`."""
        return self.upscaler.availability().as_dict()

    async def enlarge(self, image_id: str) -> tuple[dict[str, Any], bool]:
        """Enlarge a picture to the 4K frame with the upscaler model, if it has no Enlarge copy yet (DESIGN.md §28). Returns the
        updated run and whether this call made the file. Raises ImageNotFound, fourk.NotEligible (before any file work, from the
        stored size), UpscalerError (no model, or it failed), or the OSError of a full disk. Requests for one picture that overlap
        share one enlargement, and one enlargement runs at a time."""
        image = self.db.get_image(image_id)
        if image is None or image["run_id"] is None:  # an image no run owns (a staged upload) is not part of the history
            raise ImageNotFound(image_id)
        fourk.plan_enlarge(image["width"], image["height"])  # NotEligible, with the reason, before touching any file
        self._refuse_for_master(image)
        try:
            already = fourk.file_size(self.storage.enlarged_path(image["path"])) is not None
        except StorageError as exc:
            raise ImageNotFound(image_id) from exc
        flight = self._enlarging.get(image_id)
        first = flight is None
        if not already and flight is None:
            availability = self.upscaler.availability()
            if not availability.available:
                raise UpscalerUnavailable(availability.reason or "Enlarge is not available.", availability.hint)
            flight = asyncio.ensure_future(self._build_enlarged(image))
            self._enlarging[image_id] = flight
            # Whoever asked first may go away (a closed tab) while the process still runs; its outcome is still collected.
            flight.add_done_callback(lambda done: (self._enlarging.pop(image_id, None), done.cancelled() or done.exception()))
        made = False if flight is None else await asyncio.shield(flight)
        if first and made:
            self._publish_run(image["run_id"])  # other open pages show Download 4K
        payload = self.payload(image["run_id"])
        if payload is None:  # the run was deleted while the file was being made
            raise ImageNotFound(image_id)
        return payload, first and made

    async def _build_enlarged(self, image: sqlite3.Row) -> bool:
        """Make the Enlarge copy unless it is there. True if it was made now. It waits for its turn on the GPU first (a picture
        being generated holds nearly all of it: DESIGN.md §28.3). The plain copy of the same picture, if there is one, is removed:
        the better copy replaces it."""
        try:
            source, target = self.storage.abs(image["path"]), self.storage.enlarged_path(image["path"])
        except StorageError as exc:
            raise ImageNotFound(image["id"]) from exc
        # Wait for the GPU. From here to the `finally`, this enlargement holds the gate, so no run can start while it works.
        await self._take_gpu_turn(image["id"])
        try:
            # Another request for the same picture may have finished while this one waited: then there is nothing left to do
            if fourk.file_size(target) is not None:
                return False
            try:
                await self.upscaler.enlarge(source, target)
            except FileNotFoundError as exc:  # the original is gone: its run was deleted under us
                raise ImageNotFound(image["id"]) from exc
        finally:
            # always give the GPU back, even when the upscaler failed
            self._gpu_gate.release()
        with suppress(OSError, StorageError):
            self.storage.four_k_path(image["path"]).unlink(missing_ok=True)
        return True

    async def _take_gpu_turn(self, image_id: str) -> None:
        """Wait until nothing else is using the GPU, and return holding `_gpu_gate` (the caller releases it). Something is using it
        while a run is going (the loop holds the gate) and while a model is being loaded by the Load button (a worker that is
        `loading`). Whoever has to wait is announced in `enlarge_waiting`, so the page can say so; one that does not is not."""
        # True once this request has been announced as waiting: it has to be taken out of `enlarge_waiting` however this ends
        waiting = False
        try:
            while True:
                # If something is using the GPU, say once that this enlargement is waiting (the page then shows "Waiting…"). If the GPU is free
                # it starts at once, without a word.
                if (self._gpu_gate.locked() or self._worker_state["state"] == "loading") and not waiting:
                    waiting = True
                    self._enlarge_waiting.append(image_id)
                    self._publish_queue()
                # Queue for the gate. A lock hands itself on in the order it was asked, so an enlargement asked for during a run goes next, ahead
                # of the runs still queued.
                await self._gpu_gate.acquire()
                # Got the gate. But a model that is still loading (the Load button) is using the GPU without holding it: if so, give the gate
                # back and look again in a moment.
                if self._worker_state["state"] != "loading":
                    return
                self._gpu_gate.release()  # a model is loading: let the loop go on, and look again in a moment
                await asyncio.sleep(0.5)
        finally:
            # however this ended (done, or cancelled by a shutdown), the request is no longer waiting
            if waiting:
                self._enlarge_waiting.remove(image_id)
                self._publish_queue()

    async def delete(self, run_id: str) -> None:
        family_id = self._family_id_of(run_id)  # read before the run is gone: its family's first run has one variation fewer to show
        result = self.db.delete_run(run_id)
        if result == "not_found":
            raise RunNotFound(run_id)
        if result == "running":
            raise RunConflict("This run is still generating. Wait for it to finish before deleting it.")
        await asyncio.to_thread(self.storage.delete_run_files, run_id)
        self._progress.pop(run_id, None)
        self.bus.publish("run.deleted", {"id": run_id})
        self._publish_family_of(family_id)
        self._publish_queue()

    # ------------------------------------------------------------ the bin (DESIGN.md §30)
    async def bin_run(self, run_id: str) -> None:
        """Move a finished run to the bin: its files stay, it leaves the history, every open page is told (`run.updated`)."""
        result = self.db.bin_run(run_id, utcnow())
        if result == "not_found":
            raise RunNotFound(run_id)
        if result == "not_finished":
            raise RunConflict("This run has not finished. Cancel it or wait for it to finish; a run that is only waiting can be deleted for good instead.")
        self._publish_run(run_id)
        self._publish_family_of(self._family_id_of(run_id))  # a variation in the bin is not counted on its family's first run (§43.4)

    async def restore_run(self, run_id: str) -> None:
        """Take a run out of the bin: it goes back as it was, with a fresh expiry clock (§30.4)."""
        result = self.db.restore_run(run_id, utcnow())
        if result == "not_found":
            raise RunNotFound(run_id)
        if result == "not_in_bin":
            raise RunConflict("This run is not in the bin.")
        self._publish_run(run_id)
        self._publish_family_of(self._family_id_of(run_id))  # and it is counted again once it is back

    async def empty_bin(self) -> tuple[int, int]:
        """Delete for good everything in the bin, with its files: every run in it, then every picture and track in it of a run that stays
        (DESIGN.md §33.3). Returns (runs, pictures and tracks). The runs go first, so what is left to count as pictures is only that."""
        runs = await self._purge_bin(None)
        return runs, await self._purge_binned_items(None)

    # Delete runs from the bin for good, `SWEEP_BATCH` at a time so that a big bin never holds the database for long: the rows go first, in one
    # transaction; then their files, in a worker thread (the server stays responsive); then every open page is told.
    async def _purge_bin(self, cutoff: Optional[str]) -> int:
        removed = 0
        while True:
            ids = self.db.purge_bin(cutoff, SWEEP_BATCH)
            if not ids:
                break
            await asyncio.to_thread(lambda: [self.storage.delete_run_files(run_id) for run_id in ids])
            for run_id in ids:
                self._progress.pop(run_id, None)
                self.bus.publish("run.deleted", {"id": run_id})
            removed += len(ids)
        return removed

    # ------------------------------------------------------------ a single picture, track or version in the bin (DESIGN.md §33, §35)
    def _busy(self, kind: str, item_id: str) -> bool:
        """Whether Make 4K or Enlarge is working on this picture, or has it waiting (§33.2 item 4): the copy being written would be left behind.
        Only a result picture can be, and only if it exists; any other id is not busy, and the database says what is wrong with it."""
        if kind != "image" or (item_id not in self._making_4k and item_id not in self._enlarging):
            return False
        row = self.db.get_image(item_id)
        return row is not None and row["run_id"] is not None and row["kind"] == "output"

    @staticmethod
    def _picture_error(result: str, kind: str, item_id: str) -> Exception:
        """The exception for a refusal of the database (`db.bin_picture` and its neighbours), with the words the page shows."""
        what = {"image": "picture", "track": "track", "vector": "version"}[kind]
        if result == "not_found":
            return ImageNotFound(item_id)
        words = {
            "not_a_result": "Only a result can be deleted by itself: an edit's source pictures go with the run.",
            "not_finished": f"This run has not finished. Wait for it to finish before deleting one of its {what}s.",
            "run_in_bin": "This run is in the bin. Restore the run first.",
            "not_in_bin": f"This {what} is not in the bin.",
        }
        return PictureConflict("run_not_finished" if result == "not_finished" else result, words[result])

    async def bin_picture(self, kind: str, item_id: str) -> tuple[str, dict[str, Any]]:
        """Send a result picture (`kind` "image"), a track ("track") or a version of a Vector run ("vector") to the bin; its last one sends the run instead. Returns ("picture" or
        "run", the updated run). Raises ImageNotFound or PictureConflict."""
        if self._busy(kind, item_id):
            raise PictureConflict("image_busy", "Make 4K or Enlarge is working on this picture. Try again when it has finished.")
        result, run_id = self.db.bin_picture(kind, item_id, utcnow())
        if result not in ("picture", "run"):
            raise self._picture_error(result, kind, item_id)
        self._publish_run(run_id)
        payload = self.payload(run_id)
        assert payload is not None  # the run was in the database a moment ago, and only this process deletes
        # the page is told what moved in its own words: a version of a Vector run is "version" (DESIGN.md §35.4), a picture or a track "picture"
        return ("version" if kind == "vector" and result == "picture" else result), payload

    async def restore_picture(self, kind: str, item_id: str) -> dict[str, Any]:
        """Take a picture or track out of the bin, back into its run at its own place. Returns the updated run."""
        result, run_id = self.db.restore_picture(kind, item_id)
        if result != "restored":
            raise self._picture_error(result, kind, item_id)
        self._publish_run(run_id)
        payload = self.payload(run_id)
        assert payload is not None
        return payload

    async def delete_picture(self, kind: str, item_id: str) -> None:
        """Delete a picture or track for good, in or out of the bin, with its files (and its 4K and Enlarge copies). If it was its run's last,
        the whole run is deleted, as `delete` does. Every open page is told: `run.updated`, or `run.deleted` for a run that went."""
        if self._busy(kind, item_id):
            raise PictureConflict("image_busy", "Make 4K or Enlarge is working on this picture. Try again when it has finished.")
        result, run_id, item = self.db.delete_picture(kind, item_id)
        if result not in ("picture", "run"):
            raise self._picture_error(result, kind, item_id)
        if result == "run":
            await asyncio.to_thread(self.storage.delete_run_files, run_id)
            self._progress.pop(run_id, None)
            self.bus.publish("run.deleted", {"id": run_id})
            self._publish_queue()
            return
        await asyncio.to_thread(self._remove_item_files, kind, item)
        self._publish_run(run_id)

    def _remove_item_files(self, kind: str, row: sqlite3.Row) -> None:
        """In a thread: remove the files of a picture or track whose row is gone. A file that cannot be removed is logged and left (the row is
        gone either way, and a stray file is found by nothing but the disk): the delete is not undone for it."""
        try:
            if kind == "image":
                self.storage.delete_picture_files(row["path"], row["thumb_path"])
            elif kind == "vector":
                self.storage.delete_vector_files(row["run_id"], row["idx"], row["svg_path"], row["zip_path"], row["png_path"])
            else:
                self.storage.delete_track_file(row["path"])
        except (OSError, StorageError):
            log.warning("could not remove the files of %s %s", kind, row["id"], exc_info=True)

    # Delete for good the pictures and tracks that have been in the bin long enough (all of them when `cutoff` is None), wherever their run is
    # (§33.2 item 7): the rows in one transaction, `SWEEP_BATCH` at a time, then their files in a thread, then every page that shows the run is told.
    async def _purge_binned_items(self, cutoff: Optional[str]) -> int:
        removed = 0
        while True:
            purged = self.db.purge_binned_items(cutoff, SWEEP_BATCH)
            if not purged:
                break
            await asyncio.to_thread(lambda: [self._remove_item_files(kind, row) for kind, row in purged])
            for run_id in {row["run_id"] for _, row in purged}:
                self._publish_run(run_id)
            removed += len(purged)
        return removed

    # ------------------------------------------------------------ expiry
    async def purge_builder_bin(self, cutoff: Optional[str]) -> int:
        """Delete for good the prompts and chats that went to the bin before `cutoff` (all of them for None: Empty bin, or no bin), and the folders of those chats
        (DESIGN.md §37.3 rule 1). The pictures made from a deleted prompt are not touched. Every open page is told."""
        from .builder.files import remove_chat_files
        from .builder.store import BuilderStore

        store, removed = BuilderStore(self.db), 0
        while True:
            gone = store.purge(cutoff, SWEEP_BATCH)
            if not (gone["prompt"] or gone["chat"]):
                return removed
            await asyncio.to_thread(lambda: [remove_chat_files(self.storage, chat_id) for chat_id in gone["chat"]])
            for kind, ids in gone.items():
                for item_id in ids:
                    self.bus.publish("builder.changed", {"kind": kind, "id": item_id})
            removed += len(gone["prompt"]) + len(gone["chat"])
            if gone["prompt"]:
                self._publish_projects()

    async def sweep_expired(self) -> int:
        """The daily clean-up. First the runs whose time in the bin is over are deleted for good (everything in the bin when there is
        no bin); then finished runs older than the retention period are moved to the bin, or deleted if there is none. Kept runs, and
        runs that are queued or running, are never touched. Returns how many runs were deleted for good."""
        bin_days = self.settings.bin_days
        now = datetime.now(timezone.utc)
        # 1. Delete for good what has been in the bin long enough (all of it when there is no bin)
        bin_cutoff = format_ts(now - timedelta(days=bin_days)) if bin_days > 0 else None
        removed = await self._purge_bin(bin_cutoff)
        if removed:
            log.info("deleted %d run(s) that had been in the bin for %d day(s) (STUDIO_BIN_DAYS)", removed, bin_days)
        # ...and the pictures and tracks that were deleted by themselves, on the same clock (§33.2 item 7), wherever their run is
        pictures = await self._purge_binned_items(bin_cutoff)
        if pictures:
            log.info("deleted %d picture(s) and track(s) that had been in the bin for %d day(s) (STUDIO_BIN_DAYS)", pictures, bin_days)
        built = await self.purge_builder_bin(bin_cutoff)  # and the Prompt builder's prompts and chats, on the same clock (§37.3 rule 1)
        if built:
            log.info("deleted %d prompt(s) and chat(s) that had been in the bin for %d day(s) (STUDIO_BIN_DAYS)", built, bin_days)
        days = self.settings.retention_days
        if days <= 0:
            return removed
        # 2. Expire. Finished runs older than the retention move to the bin, or are deleted outright when there is no bin.
        cutoff = format_ts(now - timedelta(days=days))
        moved = 0
        expired = 0
        while True:
            # with a bin: only mark the runs (their files stay, and every page is told that the run changed)
            if bin_days > 0:
                ids = self.db.expire_to_bin(cutoff, utcnow(), SWEEP_BATCH)
                if not ids:
                    break
                for run_id in ids:
                    self._publish_run(run_id)
                moved += len(ids)
            else:
                # without a bin: delete the rows and the files, as it was before the bin existed
                ids = self.db.delete_expired(cutoff, SWEEP_BATCH)
                if not ids:
                    break
                await asyncio.to_thread(lambda: [self.storage.delete_run_files(run_id) for run_id in ids])
                for run_id in ids:
                    self._progress.pop(run_id, None)
                    self.bus.publish("run.deleted", {"id": run_id})
                expired += len(ids)
        if moved:
            log.info("moved %d run(s) older than %d day(s) to the bin (STUDIO_RETENTION_DAYS)", moved, days)
        if expired:
            log.info("expired %d run(s) older than %d day(s) (STUDIO_RETENTION_DAYS)", expired, days)
        return removed + expired

    async def _janitor(self) -> None:
        while True:
            try:
                await self.sweep_expired()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("the expiry sweep failed; it will be tried again at the next interval")
            try:
                await self.sweep_speech_temp()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("the clean-up of unsaved voice recordings and candidates failed; it will be tried again at the next interval")
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)

    async def sweep_uploads(self) -> int:
        """Remove staged uploads that no run claimed within STUDIO_UPLOAD_TTL_HOURS, and stray files."""
        return await asyncio.to_thread(inputs_mod.sweep_staged, self.db, self.storage, self.settings.upload_ttl_hours)

    async def _upload_janitor(self) -> None:
        while True:
            try:
                await self.sweep_uploads()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("the upload clean-up failed; it will be tried again at the next interval")
            await asyncio.sleep(UPLOAD_SWEEP_SECONDS)

    # ------------------------------------------------------------ the loop
    async def _loop(self) -> None:
        while True:
            row = None if self._queue_paused else self.db.next_queued()  # Pause: nothing new is started (the job that was going has finished: this is after it)
            if row is None:
                self._wakeup.clear()
                if self._queue_paused or self.db.next_queued() is None:  # re-check after clear: no lost wake-ups. Paused is idle: a loaded model is unloaded after the idle timeout
                    await self._wait_while_idle()
                continue
            try:
                async with self._gpu_gate:  # not while an enlargement is using the GPU
                    await self._execute(row)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("unexpected error while running %s", row["id"])
                self._finish(row["id"], "failed", "Internal error while running this job.", "See the server log for details.")
            finally:
                self._current = None

    async def _execute(self, row: sqlite3.Row) -> None:
        run_id = row["id"]
        if not self.db.mark_running(run_id, utcnow()):
            return  # deleted (or otherwise changed) since it was picked
        self._current = run_id
        self._publish_run(run_id)
        self._publish_queue()
        if row["mode"] == SPEECH and not self.speech.has_work(row):  # a reading with nothing left to make (a Continue that came too late): done, no worker needed
            self._finish(run_id, "done")
            return
        try:
            try:
                started_worker = False
                async with self._lifecycle:  # not while an Unload or the idle timeout is stopping it
                    try:
                        started_worker = await self._prepare_worker(self._kind_of(row))
                        if row["mode"] == VIDEO and not started_worker:
                            # The video worker holds nothing: the program a clip runs takes the memory, and takes it for every clip. So the check that `_prepare_worker` makes for a
                            # worker it has just started is made here for one that is already there (the other models have been stopped by now, to make room).
                            shortfall = self._memory_shortfall(self._kind_of(row))
                            if shortfall:
                                raise _MemoryShortfall(shortfall)
                    except _MemoryShortfall as short:
                        self._finish(run_id, "failed", str(short), self._memory_hint())
                        return
                    # Anything stale goes, and only now: a worker that was being stopped (by an Unload this run waited
                    # for, or by `_prepare_worker` making room for the other model) reports its exit as the run's
                    # current event, and it must not be taken for a crash. Nothing of this run's own can be here yet.
                    while not self._run_events.empty():
                        self._run_events.get_nowait()
                if run_id in self._cancel_requested:  # cancelled while the worker was starting
                    if started_worker:
                        self._set_worker_state("unloaded")
                    self._finish(run_id, "canceled")
                    return
                if row["mode"] == VIDEO:  # the start picture, made the clip's own size, goes beside the clip (a picture can be large: not on the event loop)
                    await asyncio.to_thread(self.video.prepare_start, row)
                local = self._local_edit_of(row)
                if local is not None:  # a local edit: the model is sent the picture with the region outlined, made now from the run's own copies (DESIGN.md §48.3)
                    await asyncio.to_thread(self._prepare_marked, row, local)
                await self._worker.send({"cmd": "run", "job": self._job_for(row)})
            except ValueError as exc:  # a job that cannot be made: a reading whose voice was deleted since it began, a start picture that is gone
                self._finish(run_id, "failed", str(exc))
                self._set_worker_state("ready" if self._worker.alive() else "unloaded")
                return
            except (WorkerGone, OSError) as exc:
                self._set_worker_state("error", f"Could not start the {self._worker.kind} worker: {exc}", "See the server log for details.")
                self._finish(run_id, "failed", f"Could not start the {self._worker.kind} worker: {exc}")
                return
            await self._consume(row)
        except asyncio.CancelledError:
            self._finish(run_id, "failed", SHUTDOWN_MESSAGE)
            raise

    async def _consume(self, row: sqlite3.Row) -> None:
        run_id = row["id"]
        vector_run = row["mode"] == "vector"
        speech_run = row["mode"] == SPEECH
        storage_error: Optional[str] = None
        drawings: dict[int, tuple[int, Path]] = {}  # a vector run's finished drawings, by version number: (seed, the file in the run's folder)
        while True:
            event = await self._run_events.get()
            kind = event.get("event")
            if kind == "run_started":
                self._set_worker_state("busy")
            elif kind == "progress":
                progress = {k: event.get(k) for k in ("image", "of", "step", "steps")}
                # a music run says which stage it is in (compose, render, finish); a vector run is in its `draw` stage for as long as the model is
                # working, which the worker does not say (it is the image worker, and an image run has no stages), then in its `trace` stage (below)
                stage = event.get("stage") or ("draw" if vector_run else None)
                if stage:
                    progress["stage"] = stage
                self._report_progress(run_id, progress)
            elif kind == "image_done" and vector_run:
                try:
                    drawings[int(event["idx"])] = (int(event["seed"]), await self._accept_drawing(row, event))
                except Exception as exc:
                    log.exception("could not store drawing %s of run %s", event.get("idx"), run_id)
                    storage_error = storage_error or f"A drawing could not be stored: {exc}"
            elif kind == "image_done":
                try:
                    await self._accept_image(row, event)
                except Exception as exc:
                    log.exception("could not store image %s of run %s", event.get("idx"), run_id)
                    storage_error = storage_error or f"An image could not be stored: {exc}"
            elif kind == "track_done":
                try:
                    await self._accept_track(row, event)
                except Exception as exc:
                    log.exception("could not store track %s of run %s", event.get("idx"), run_id)
                    storage_error = storage_error or f"A track could not be stored: {exc}"
            elif kind == "video_done":
                try:
                    await asyncio.to_thread(self.video.accept_clip, row, event)
                    self._publish_run(run_id)
                except Exception as exc:  # a file that is not the clip that was asked for (MediaError, in words), a disk that is full, a path outside the folder
                    log.exception("could not take in the clip of run %s", run_id)
                    storage_error = storage_error or f"The clip could not be finished: {exc}"
            elif kind == "piece_done" and speech_run and not self.speech.is_reading(row):  # a sample, or a candidate of a voice design (DESIGN.md §38.4)
                try:
                    await asyncio.to_thread(self.speech.voices.accept_file, row, event)
                    self._publish_run(run_id)  # (for a hidden run this is the `speech.job` event, with the files that exist now)
                except Exception as exc:
                    log.exception("could not take in file %s of run %s", event.get("key"), run_id)
                    storage_error = storage_error or f"A file could not be stored: {exc}"
            elif kind == "piece_done" and speech_run:
                try:
                    made = await asyncio.to_thread(self.speech.accept_piece, row, event)
                    self.bus.publish("reading.piece", {"run_id": run_id, **made})
                    self._publish_run(run_id)
                except Exception as exc:
                    log.exception("could not take in piece %s of run %s", event.get("key"), run_id)
                    storage_error = storage_error or f"A piece of the reading could not be stored: {exc}"
            elif kind == "run_finished":
                if storage_error:
                    self._finish(run_id, "failed", storage_error, "Check free disk space and the server log.")
                elif speech_run:
                    self._set_worker_state("ready")
                    self._after_part(run_id)
                    return
                elif vector_run:
                    # The model has drawn everything and is idle: say so before the clean-up starts, which takes the CPU and not the model. The run is
                    # finished when its last version is (DESIGN.md §31.12.5).
                    self._set_worker_state("ready")
                    await self._trace_drawings(row, drawings)
                    return
                else:
                    self._finish(run_id, "done")
                    if row["mode"] == VIDEO:  # a clip that was made is one more measured time: every open page estimates the next clip from it (DESIGN.md §46.8)
                        self.publish_capabilities()
                self._set_worker_state("ready")
                return
            elif kind == "run_canceled":
                if storage_error:
                    log.warning("run %s was canceled after a storage problem: %s", run_id, storage_error)
                self._finish(run_id, "canceled")
                self._set_worker_state("ready")
                return
            elif kind == "run_failed":
                error = event.get("error") or {}
                message = self._with_partial(run_id, row, error.get("message") or ("Speech generation failed." if speech_run else "Image generation failed."))
                self._finish(run_id, "failed", message, error.get("hint"))
                if self._worker_state["state"] == "busy":
                    self._set_worker_state("ready")
                return
            elif kind == "worker_exited":
                message = f"The {event.get('kind', 'image')} worker stopped unexpectedly (exit code {event.get('returncode')})."
                self._finish(run_id, "failed", self._with_partial(run_id, row, message), WORKER_RESTART_HINT)
                return

    def _after_part(self, run_id: str) -> None:
        """A part of a reading is made (DESIGN.md §38.6 item 3). If more is left the reading goes to the back of the queue, where anything made while the
        part was being worked on is ahead of it; this is how a picture or a song you ask for in the middle of a book runs between two parts. With nothing
        waiting the loop takes the reading again at once and the model is still loaded. If a Cancel arrived as the part ended, the reading is canceled."""
        if self.speech.pieces_left(run_id):
            if run_id in self._cancel_requested:
                self._finish(run_id, "canceled")
            elif self.db.requeue_run(run_id):
                self._progress.pop(run_id, None)
                self._current = None
                self._publish_run(run_id)
                self._publish_queue()
            else:  # the run is gone or was changed under us: nothing to put back
                self._current = None
            return
        self._finish(run_id, "done")

    def _report_progress(self, run_id: str, progress: dict[str, Any]) -> None:
        """Remember a run's progress for its payload and tell every open page."""
        self._progress[run_id] = progress
        self.bus.publish("run.progress", {"id": run_id, "progress": progress})

    # ------------------------------------------------------------ a vector run (DESIGN.md §31.12.5)
    async def _accept_drawing(self, row: sqlite3.Row, event: dict[str, Any]) -> Path:
        """Take one finished drawing from the image worker: check that it is a file in the run's own image folder, as for a picture, then move it to
        the run's vector folder as `<idx>-source.png`. It is not stored as a picture: no `images` row and no thumbnail, because a vector run has no
        pictures, only the drawings the clean-up starts from (kept so that it can be run again with other settings, §31.12.9 item 6)."""
        run_id = row["id"]
        source = self.storage.accept_worker_image(str(event["path"]), run_id)
        target = self.storage.vector_dir(run_id) / f"{int(event['idx'])}-source.png"
        await asyncio.to_thread(self._move_drawing, source, target)
        return target

    @staticmethod
    def _move_drawing(source: Path, target: Path) -> None:
        """In a thread: move a drawing into the run's vector folder (one rename: both are on the data volume). The image folder it came from is not
        removed here: the worker is still drawing the next picture and makes that folder again just before it writes it, so removing an empty one now
        could take it away between the worker making it and writing into it. `_trace_drawings` removes it once the worker is done."""
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, target)

    async def _trace_drawings(self, row: sqlite3.Row, drawings: dict[int, tuple[int, Path]]) -> None:
        """The trace stage, and the end of a vector run: clean up each drawing, in order, into an SVG with its layers and its check, and store each
        as a `vectors` row as soon as it is done (the card shows them as they arrive). Cancel stops it at once, in the middle of a drawing too.
        A drawing that cannot be cleaned up is a version that is missing and is named in the run's error text; the run is `done` if at least one
        version was made and `failed` if none was, because a run with no result is not a success (DESIGN.md §31.12.5)."""
        run_id = row["id"]
        # The worker has drawn everything, so the folder its pictures were written to is empty (each was moved out): a vector run keeps none under `images`
        await asyncio.to_thread(self._remove_empty_folder, self.storage.run_dir(run_id))
        options = json.loads(row["options_json"])
        clean_up = vector_mod.VectorOptions(
            colours=options["colours"], palette=tuple(options["palette"]), kind=options["kind"], width_mm=options["width_mm"],
            height_mm=options["height_mm"], layers_by=options["layers_by"], arrangement=options["arrangement"], bleed_mm=options["bleed_mm"],
            stack_order=options.get("stack_order", vector_mod.STACK_ORDER_DEFAULT),  # a run made in 1.17 stored none
            min_feature_mm=options["min_feature_mm"], kerf_mm=options["kerf_mm"],
            thin_lines=options.get("thin_lines", vector_mod.THIN_LINES_DEFAULT))  # a run made before 1.23 stored none: it was cleaned up as `drop`
        problems: list[tuple[str, Optional[str]]] = []  # (message, hint) for each version that is missing, with its number in the message
        made = 0
        for idx in sorted(drawings):
            if run_id in self._cancel_requested:  # asked for between two versions
                self._finish(run_id, "canceled")
                return
            self._report_progress(run_id, {"image": idx + 1, "of": row["num_images"], "step": 0, "steps": 1, "stage": "trace"})
            seed, source = drawings[idx]
            result = await self._clean_up(row, idx, seed, source, clean_up)
            # Asked for while it worked: the job was killed, so nothing of it was stored (a version that was finished before the kill reached it is
            # kept, as a finished picture is when a picture run is canceled)
            if run_id in self._cancel_requested:
                self._finish(run_id, "canceled")
                return
            if result.ok:
                made += 1
                self._publish_run(run_id)
            else:
                # named by its seed, not its place: a place changes when another version is deleted, a seed never does (DESIGN.md §35.3 item 8)
                problems.append((f"The version with seed {seed} could not be made: {result.message}", result.hint))
        # what the card says about the versions that are missing: all of them in one text, and the first hint there is
        message = " ".join(text for text, _ in problems) or None
        hint = next((hint for _, hint in problems if hint), None)
        self._finish(run_id, "done" if made else "failed", message, hint)

    async def _clean_up(self, row: sqlite3.Row, idx: int, seed: int, source: Path, options: vector_mod.VectorOptions) -> vectorrun.JobResult:
        """Clean up one drawing (§31.12.4) and store what it made. The job works in a folder of its own inside the run's, which is removed whatever
        happens; the three files it makes are moved to their final names only when all of them are there and the check can be read, so a version is
        stored whole or not at all. Returns the job's result, with the message of what went wrong in it when the version is missing."""
        run_id = row["id"]
        work = self.storage.vector_dir(run_id) / f"work-{idx}"
        try:
            options_file = await asyncio.to_thread(self._prepare_work, work, options)
            started = time.monotonic()
            try:
                result = await vectorrun.run_job(self.settings, source, options_file, work, timeout=self.vector_job_timeout,
                                                 on_start=self._set_tracing)
            except OSError as exc:  # the process could not be started at all (the command is not there)
                log.warning("could not start the vector clean-up: %s", exc)
                return vectorrun.JobResult(message=f"The clean-up could not be started: {exc.strerror or exc}", hint=vectorrun.SEE_THE_LOG)
            finally:
                self._tracing = None
            if not result.ok:
                return result
            check = result.check or {}  # `ok` means there is one
            try:
                summary = vectorrun.summarize(check)
            except ValueError as exc:  # a check that does not have what the contract says: the version is missing, and nothing half-formed is stored
                log.warning("the clean-up of version %d of run %s gave a check that cannot be read: %s", idx + 1, run_id, exc)
                return vectorrun.JobResult(message=f"The clean-up gave a check the studio could not read ({exc}).", hint=vectorrun.SEE_THE_LOG)
            try:
                vector_row = await asyncio.to_thread(self._store_version, row, idx, seed, work, check, summary)
            except OSError as exc:  # a file the job did not write, or a disk that is full
                log.warning("could not store version %d of run %s: %s", idx + 1, run_id, exc)
                return vectorrun.JobResult(message=f"The clean-up's files could not be stored: {exc.strerror or exc}", hint=vectorrun.SEE_THE_LOG)
            self.db.add_vector(vector_row)
            # How long the clean-up took is what the Spark checklist asks for (SPARK_TEST.md section 28 (b)): the card shows the whole run,
            # drawing included, and the drawing and the tracing are different machines' work (the GPU and the CPU).
            log.info("run %s version %d traced in %.1fs (%d colours, %d layers)", run_id, idx + 1, time.monotonic() - started,
                     summary.colours, summary.layers)
            return result
        finally:
            await asyncio.to_thread(shutil.rmtree, work, True)

    @staticmethod
    def _remove_empty_folder(folder: Path) -> None:
        """In a thread: remove a folder if it is empty. One that is not (or is not there) is left alone."""
        with suppress(OSError):
            folder.rmdir()

    def _set_tracing(self, proc: asyncio.subprocess.Process) -> None:
        """Remember the clean-up process of the run that is going, so that Cancel can kill it (`cancel`). A Cancel that came in before the process
        existed (while its folder was being made, or while it was starting) could not kill it then, so it is killed now, before it has done anything."""
        self._tracing = proc
        if self._current in self._cancel_requested:
            with suppress(ProcessLookupError):
                proc.kill()

    @staticmethod
    def _prepare_work(work: Path, options: vector_mod.VectorOptions) -> Path:
        """In a thread: make the job's folder and write its options file (`VectorOptions.to_json`) into it. Returns the file."""
        work.mkdir(parents=True, exist_ok=True)
        options_file = work / "options.json"
        options_file.write_text(json.dumps(options.to_json()), encoding="utf-8")
        return options_file

    def _store_version(self, row: sqlite3.Row, idx: int, seed: int, work: Path, check: dict[str, Any], summary: vectorrun.Summary) -> dict[str, Any]:
        """In a thread: move the job's three files to `<idx>.svg`, `<idx>-layers.zip` and `<idx>.png` in the run's vector folder, and return the
        `vectors` row for them. Raises OSError if a file is missing (or cannot be moved) and, in that case, leaves no final file behind."""
        folder = self.storage.vector_dir(row["id"])
        finals = [folder / f"{idx}.svg", folder / f"{idx}-layers.zip", folder / f"{idx}.png"]
        for name in vectorrun.OUTPUT_FILES:  # all there before any is moved
            if not (work / name).is_file():
                raise FileNotFoundError(f"the clean-up did not write {name}")
        try:
            for name, final in zip(vectorrun.OUTPUT_FILES, finals):
                os.replace(work / name, final)
        except OSError:
            for final in finals:
                final.unlink(missing_ok=True)
            raise
        return {
            "id": secrets.token_hex(16), "run_id": row["id"], "idx": idx, "seed": seed, "width_mm": summary.width_mm, "height_mm": summary.height_mm,
            "colours": summary.colours, "layers": summary.layers, "bytes": finals[0].stat().st_size, "check_json": json.dumps(check),
            "svg_path": self.storage.rel(finals[0]), "zip_path": self.storage.rel(finals[1]), "png_path": self.storage.rel(finals[2]),
            "created_at": utcnow(),
        }

    async def _wait_while_idle(self) -> None:
        """Wait for work. A loaded model is unloaded (worker exits, memory freed) after the idle timeout. The clock is
        not running while the model is still loading (a Load without a run): the worker's report that it is ready, or
        that the load failed, wakes this up so the countdown starts then (DESIGN.md §25.3)."""
        if not self._worker.alive() or self._worker_state["state"] == "loading":
            await self._wakeup.wait()
            return
        timeout = self.settings.idle_timeout_min * 60
        self._unload_at = time.time() + timeout
        self.bus.publish("worker.state", self.worker_status())
        try:
            await asyncio.wait_for(self._wakeup.wait(), timeout)
        except asyncio.TimeoutError:
            async with self._lifecycle:
                if self._worker.alive():  # an Unload may have got there first
                    log.info("unloading the model after %.1f idle minute(s)", self.settings.idle_timeout_min)
                    self._unload_at = None
                    await self._worker.stop()
        finally:
            if self._unload_at is not None:
                self._unload_at = None
                self.bus.publish("worker.state", self.worker_status())

    # ------------------------------------------------------------ load and unload on request (DESIGN.md §25)
    def _kind_of(self, row: sqlite3.Row) -> str:
        """The model key of the worker a run needs (`model_key`). A speech or video run says which engine and variant in its options (DESIGN.md §38.6, §46.6)."""
        if row["mode"] in (SPEECH, VIDEO):  # a clip says which engine and which quality's checkpoint in its options (DESIGN.md §46.6)
            options = json.loads(row["options_json"])
            return model_key(row["mode"], options["engine"], options["variant"])
        if row["mode"] == "music":  # a run from before 1.31 has no model in its options: MiniMax-Music3 made it
            return self._music_key(json.loads(row["options_json"] or "{}").get("music_model") or music_models.MINIMAX)
        if row["mode"] == "generate":  # a run of another image model says so in its options (DESIGN.md §52.5); every run before 1.32 has none, and is Qwen-Image 2.1's
            return model_key("image", json.loads(row["options_json"] or "{}").get("image_model") or "")
        return "image"

    async def _prepare_worker(self, kind: str) -> bool:
        """Make the worker for model key `kind` the one that is running, starting it (and stopping the other model's, which is idle:
        nothing calls this while a run is using it) if need be. The caller holds the lifecycle lock. True if a process
        was started. Raises _MemoryShortfall, with the state already set to an error, if the model would not fit."""
        previous: Optional[str] = None
        if self._worker.alive() and self._model != kind:
            previous = self._model
            log.info("unloading the %s model to make room for the %s model", self._model, kind)
            self._unload_at = None
            await self._worker.stop()  # its exit report sets the state to unloaded before this returns
        self._worker = self._client_for(kind)
        if self._worker.alive():
            return False
        self._model = kind
        shortfall = self._memory_shortfall(kind)
        if shortfall:
            self._set_worker_state("error", shortfall, self._memory_hint())
            raise _MemoryShortfall(shortfall)
        self._load_after = previous  # after the stop above, which ends the state it was set in
        self._set_worker_state("loading")
        await self._worker.start()
        return True

    async def load_model(self, kind: str = "image", engine: str = "", variant: str = "") -> bool:
        """Start loading a model now, without a run. True if a load was started, False if there was nothing to do
        (it is loading or loaded already, or a run is using a model). Loading one model unloads the other first.
        For `kind` "speech" the engine (and, if it has several, the variant) must be named; the variant defaults to the one that speaks the preset
        voices (DESIGN.md §38.3). Raises ModelRefused."""
        if kind not in (*KINDS, SPEECH, VIDEO):
            raise ModelRefused(422, "unknown_model", f"There is no {kind!r} model; use one of: {', '.join((*KINDS, SPEECH, VIDEO))}.")
        key = kind
        if kind == SPEECH:
            key = self._speech_key(engine, variant)
        if kind == VIDEO:
            key = self._video_key(engine, variant)
        if kind == MUSIC:  # the model's id (`musicmodels`); empty is the default one (DESIGN.md §51.3)
            key = self._music_key_checked(engine)
        if kind == "image" and engine:  # another image model than the studio's own (DESIGN.md §52.4)
            key = self._image_key_checked(engine)
        if self.settings.idle_timeout_min <= 0:
            raise ModelRefused(409, "no_idle_time",
                               "The model unloads as soon as it is idle (STUDIO_IDLE_TIMEOUT_MIN=0), so loading it ahead of "
                               "time would unload it again at once.", "Set STUDIO_IDLE_TIMEOUT_MIN above 0 to use Load model.")
        async with self._lifecycle:
            if self._current is not None:
                return False
            if self._worker.alive() and self._model == key and self._worker_state["state"] in ("loading", "ready", "busy"):
                return False
            # else nothing is loaded, or the other model is (it is unloaded first), or this worker is running but has
            # no model (a load that failed, or a run canceled while it started): it is asked to load below
            try:
                await self._prepare_worker(key)
            except _MemoryShortfall as short:
                raise ModelRefused(409, "not_enough_memory", str(short), self._memory_hint()) from short
            except (WorkerGone, OSError) as exc:
                message = f"Could not start the {kind} worker: {exc}"
                self._set_worker_state("error", message, "See the server log for details.")
                raise ModelRefused(503, "worker_failed", message, "See the server log for details.") from exc
            self._set_worker_state("loading")
            try:
                await self._worker.send({"cmd": "load"})
            except (WorkerGone, OSError) as exc:
                message = f"Could not start the {kind} worker: {exc}"
                self._set_worker_state("error", message, "See the server log for details.")
                raise ModelRefused(503, "worker_failed", message, "See the server log for details.") from exc
        self._wakeup.set()  # the job loop is waiting without a worker (or with a timer): let it look again
        return True

    def _video_key(self, engine: str = "", variant: str = "") -> str:
        """The model key of the video engine in a quality's checkpoint, checked (DESIGN.md §46.10): the engine must be the one this pipeline offers and the variant one it has (both
        default to the studio's own), and the licence must have been acknowledged: no model is loaded before that (criterion 447). Raises ModelRefused."""
        engine = engine or self.video.engine_id()
        if engine not in video_registry.engine_ids(self.settings.pipeline):
            raise ModelRefused(422, "unknown_engine", f"There is no video engine {engine!r} on this server.")
        try:
            described = video_registry.info(engine)
        except PipelineError as exc:
            raise ModelRefused(409, "engine_unavailable", exc.message, exc.hint) from exc
        variant = variant or described.default_variant
        if variant not in described.variants:
            raise ModelRefused(422, "unknown_variant", f"The {described.title} engine has no variant {variant!r}; it has: {', '.join(described.variants)}.")
        if not self.video.licence()["accepted"]:
            raise ModelRefused(409, "licence_not_accepted", "You need to acknowledge the video model's licence first.", "Open the Video tab, read the licence and tick the box.")
        return model_key(VIDEO, engine, variant)

    def _speech_key(self, engine: str, variant: str = "") -> str:
        """The model key of a speech engine, checked: the engine must be one this setting offers and the variant one it has. Raises ModelRefused."""
        if engine not in speech_registry.engine_ids(self.settings.pipeline, self.settings.speech_engines):
            raise ModelRefused(422, "unknown_engine", f"There is no speech engine {engine!r} on this server.")
        try:
            described = speech_registry.info(engine)
        except PipelineError as exc:
            raise ModelRefused(409, "engine_unavailable", exc.message, exc.hint) from exc
        variant = variant or described.preset_variant
        if variant not in described.variants:
            raise ModelRefused(422, "unknown_variant", f"The {described.title} engine has no variant {variant!r}; it has: {', '.join(described.variants)}.")
        return model_key(SPEECH, engine, variant)

    async def unload_model(self, kind: Optional[str] = None) -> bool:
        """Unload the model now (only `kind`'s, if one is named; "speech" or "video" means whichever engine of it is loaded). True if a worker was stopped.
        Raises ModelRefused while a run is running."""
        if kind is not None and kind not in (*KINDS, SPEECH, VIDEO):
            raise ModelRefused(422, "unknown_model", f"There is no {kind!r} model; use one of: {', '.join((*KINDS, SPEECH, VIDEO))}.")
        async with self._lifecycle:
            if self._current is not None:
                raise ModelRefused(409, "busy", "The model is working on a run. Cancel it or wait for it to finish.")
            if not self._worker.alive() or (kind is not None and key_kind(self._model) != kind):
                return False
            loading = self._worker_state["state"] == "loading"  # a worker that is loading hears no polite request
            self._unload_at = None
            await self._worker.stop(busy=loading)
        self._wakeup.set()  # drop the idle timer that was running for the worker that is gone
        return True

    def _memory_hint(self) -> str:
        """The advice that goes with a refusal for too little free memory; it mentions Unload from memory when the Prompt builder is set up (criterion 249)."""
        return sysinfo.memory_hint(self.settings.builder_configured)

    def _speech_needed_gb(self, engine_id: str) -> Optional[float]:
        """The free memory a speech engine needs before it loads (DESIGN.md §38.6): the person's STUDIO_SPEECH_MIN_FREE_GB if set; else, for the
        real engines, the engine's own estimate of what the loaded model takes plus 4 GB for what it works with and for the other programs; the fake
        engines have no check unless the setting asks for one, so that a test never depends on how much memory the machine has."""
        if self.settings.speech_min_free_gb is not None:
            return self.settings.speech_min_free_gb
        if self.settings.pipeline == "fake":
            return None
        try:
            return speech_registry.info(engine_id).memory_gb + 4.0
        except PipelineError:
            return None

    def _video_needed_gb(self, engine_id: str) -> Optional[float]:
        """The free memory a clip needs before it starts (DESIGN.md §46.8): the person's STUDIO_VIDEO_MIN_FREE_GB if set (0 turns the check off); else, for the real engine, the most
        the machine's memory was seen to use for a clip (the engine's own `memory_gb`, measured on the Spark: 55.6 GiB for 30 seconds) plus 4 GB for the programs beside it; the fake engine
        has no check unless the setting asks for one, so that a test never depends on how much memory the machine has."""
        if self.settings.video_min_free_gb is not None:
            return self.settings.video_min_free_gb or None
        if self.settings.pipeline == "fake":
            return None
        try:
            return video_registry.info(engine_id).memory_gb + 4.0
        except (PipelineError, video_registry.UnknownEngine):  # an engine that is not known has no number: the load refuses it by name, not this check
            return None

    def _memory_shortfall(self, kind: str = "image") -> Optional[str]:
        """Fail fast (decision #19) instead of starting a load that can't fit next to Hermes. `kind` is a model key."""
        what = key_kind(kind)
        if what == VIDEO:
            needed = self._video_needed_gb(kind.split(":")[1])
            setting, label = "STUDIO_VIDEO_MIN_FREE_GB", "video "
        elif what == SPEECH:
            engine_id = kind.split(":")[1]
            needed = self._speech_needed_gb(engine_id)
            setting, label = "STUDIO_SPEECH_MIN_FREE_GB", "speech "
        elif what == "image" and key_engine(kind):  # another image model: its manifest's own number (never checked with the fake pipeline, so that a test does not depend on the machine's memory)
            other = self.settings.image_registry().info(key_engine(kind))
            needed = None if self.settings.pipeline == "fake" else other.min_free_gb
            setting, label = f"\"min_free_gb\" in {other.file}", f"{other.name} "
        else:
            needed = self.settings.music_min_free_gb if what == "music" else self.settings.min_free_gb
            setting, label = ("STUDIO_MUSIC_MIN_FREE_GB", "music ") if what == "music" else ("STUDIO_MIN_FREE_GB", "")
        if needed is None:
            return None
        mem = sysinfo.memory()
        if mem is None:
            log.warning("could not read free memory; skipping the pre-load memory check")
            return None
        if mem["available_gb"] < needed:
            return (f"Not enough free memory to load the {label}model: "
                    f"{mem['available_gb']:.1f} GB available, {needed:g} GB required ({setting}).")
        return None

    async def _probe_subprocess(self, kind: str) -> dict[str, Any]:
        """Run one model's start-up check in a worker process (`--probe`) and return its result. `kind` is a model key."""
        result: dict[str, Any] = {}
        proc: Optional[asyncio.subprocess.Process] = None
        # a start-up check only needs the command line, so it never makes a client the job manager would then keep (and show as a worker)
        client = self._clients.get(kind) or self._make_client(kind)
        try:
            proc = await asyncio.create_subprocess_exec(
                *client.command(probe=True), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, env=worker_env(self.settings, client.kind, client.engine), limit=1 << 20)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), PROBE_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                out = b""
                result = {"ok": False, "error": {"kind": "error", "message": "The start-up capability check timed out.", "hint": None}}
            for line in reversed(out.decode("utf-8", "replace").splitlines()):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("event") == "probe":
                    result = event
                    break
        except OSError as exc:
            result = {"ok": False, "error": {"kind": "error", "message": f"Could not run the capability check: {exc}", "hint": None}}
        except asyncio.CancelledError:  # server stopping: don't leave the check running behind us
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            raise
        if not result:
            result = {"ok": False, "error": {"kind": "error", "message": "The capability check produced no result.", "hint": "See the server log."}}
        return result

    async def _run_probe(self) -> None:
        """Check each pipeline and the GPU without loading weights, so problems show before the first job. The image
        model's result sets the worker state when it failed; the music model's only says whether the Music tab can work."""
        self._probe = {"state": "running"}
        music_ids = music_models.ids()
        self._music_probes = {model_id: {"state": "running"} for model_id in music_ids}  # each music model is checked in a worker of its own (DESIGN.md §51.3)
        # Each speech engine is checked in a worker process of its own, with its own libraries first on the path (DESIGN.md §38.3); an engine whose module
        # cannot even be imported is recorded without starting a process
        engines = speech_registry.engine_ids(self.settings.pipeline, self.settings.speech_engines)
        self._speech_probes = {engine_id: {"state": "checking"} for engine_id in engines}
        video_engine = self.video.engine_id()  # the video engine's own start-up check, in a worker process of its own like the speech engines' (DESIGN.md §46.6)
        self._video_probes = {video_engine: {"state": "checking"}}
        # whether ffmpeg can make the audiobook file (DESIGN.md §44.4) is looked at now, off the event loop, so that the first `capabilities` request finds it known
        await asyncio.to_thread(self.speech.audiobooks.tools)
        await asyncio.to_thread(self.video.tools)  # and whether ffmpeg and ffprobe can be run for clips (DESIGN.md §46.8)
        other_ids = self._other_image_ids()  # every other image model is checked in a worker of its own too (DESIGN.md §52.6)
        self._image_probes = {model_id: {"state": "running"} for model_id in other_ids}
        result, video, *rest = await asyncio.gather(
            self._probe_subprocess("image"), self._probe_video_engine(video_engine),
            *(self._probe_subprocess(self._music_key(model_id)) for model_id in music_ids), *(self._probe_speech_engine(e) for e in engines),
            *(self._probe_subprocess(model_key("image", model_id)) for model_id in other_ids))
        music, speech, others = rest[:len(music_ids)], rest[len(music_ids):len(music_ids) + len(engines)], rest[len(music_ids) + len(engines):]
        self._record_image_probes(other_ids, others)
        if video.get("ok"):
            self._video_probes[video_engine] = {"state": "done", "device": video.get("device")}
            log.info("video capability check passed")
        else:
            self._video_probes[video_engine] = {"state": "failed", "error": video.get("error") or {}}
            log.warning("video engine %s: %s", video_engine, (video.get("error") or {}).get("message"))
        for engine_id, outcome in zip(engines, speech):
            if outcome.get("ok"):
                self._speech_probes[engine_id] = {"state": "done", "device": outcome.get("device")}
            else:
                self._speech_probes[engine_id] = {"state": "failed", "error": outcome.get("error") or {}}
                log.warning("speech engine %s: %s", engine_id, (outcome.get("error") or {}).get("message"))
        if result.get("ok"):
            self._probe = {"state": "done", "supports": result.get("supports") or {}, "device": result.get("device")}
            log.info("capability check passed: %s", result.get("device"))
        else:
            error = result.get("error") or {}
            self._probe = {"state": "failed", "error": error}
            log.warning("capability check failed: %s", error.get("message"))
            if self._current is None and not self._worker.alive():
                state = "unavailable" if error.get("kind") == "unavailable" else "error"
                self._set_worker_state(state, error.get("message"), error.get("hint"))
        for model_id, outcome in zip(music_ids, music):
            if outcome.get("ok"):
                self._music_probes[model_id] = {"state": "done", "supports": outcome.get("supports") or {}, "device": outcome.get("device")}
                log.info("music capability check passed for %s: %s", model_id, outcome.get("device"))
            else:
                error = outcome.get("error") or {}
                self._music_probes[model_id] = {"state": "failed", "error": error}
                log.warning("music capability check failed for %s: %s", model_id, error.get("message"))
        self.publish_capabilities()
        self.bus.publish("worker.state", self.worker_status())

    def publish_capabilities(self) -> None:
        """Tell every open page that what the server can do changed (the start-up checks finished, or the video licence was acknowledged or withdrawn): each page asks again."""
        self.bus.publish("capabilities.updated", {"supports": self.supports(), "modes": self.modes(), "music": self.music_status(), "image_models": self.image_models_status(),
                                                  "vector": self.vector_status(), "speech": self.speech_status(), "video": self.video_status()})

    # The fewest seconds between two checks the person asks for: a check imports PyTorch in a process of its own, which takes a while and some memory, and a button that is pressed
    # again and again must not start one each time. A class attribute so that a test can shorten it.
    VIDEO_CHECK_SECONDS = 10.0

    def recheck_video(self) -> dict[str, Any]:
        """Run the video engine's start-up check again, because the person has put something right (a folder shared, a permission changed, a program installed) and must not have to
        restart the container to find out (DESIGN.md §46.8). The same check as at start-up, in a worker process of its own, off the event loop: this answers at once with `started`
        and the page learns the outcome from `capabilities.updated`. Settings are not read again (an environment variable changed in .env needs `docker compose up -d`, which makes a new
        container); what is looked at again is the machine: folders, permissions, files, programs. Raises `VideoRefused` (429 `video_check_too_soon`) inside the rate limit, and
        (409 `video_busy`) while a clip is being made, which a check could slow down and which needs the memory the check imports PyTorch into."""
        engine = self.video.engine_id()
        if self._video_probes.get(engine, {}).get("state") == "checking":
            return {"started": False, "state": "checking"}  # one is under way already: pressing again asks for nothing new
        running = self.db.get_run(self._current) if self._current else None
        if running is not None and running["mode"] == VIDEO:
            raise VideoRefused(409, "video_busy", "A clip is being made, so the video program cannot be checked now.", "Check again when it is done.")
        waited = time.monotonic() - self._video_check_at
        if waited < self.VIDEO_CHECK_SECONDS:
            raise VideoRefused(429, "video_check_too_soon", f"The video program was checked {waited:.0f} seconds ago.", f"Wait {self.VIDEO_CHECK_SECONDS - waited:.0f} seconds and press it again.")
        self._video_check_at = time.monotonic()
        self.video.forget_tools()
        self._video_probes[engine] = {"state": "checking"}
        self.publish_capabilities()
        self._video_check_task = asyncio.create_task(self._run_video_check(engine), name="video-check")
        return {"started": True, "state": "checking"}

    async def _run_video_check(self, engine_id: str) -> None:
        """The work of `recheck_video`: the engine's check in its worker process, its outcome kept as the start-up check's is, and every open page told."""
        try:
            await asyncio.to_thread(self.video.tools)  # ffmpeg and ffprobe again, off the event loop
            outcome = await self._probe_video_engine(engine_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # whatever went wrong is the answer, in words: the tab must not stay on "checking" for ever
            log.exception("the video check failed")
            outcome = {"ok": False, "error": {"kind": "error", "message": f"The video check could not be run: {exc}", "hint": "See the server's log."}}
        if outcome.get("ok"):
            self._video_probes[engine_id] = {"state": "done", "device": outcome.get("device")}
            log.info("video capability check passed (asked for again)")
        else:
            self._video_probes[engine_id] = {"state": "failed", "error": outcome.get("error") or {}}
            log.warning("video engine %s (asked for again): %s", engine_id, (outcome.get("error") or {}).get("message"))
        self.publish_capabilities()

    async def _probe_video_engine(self, engine_id: str) -> dict[str, Any]:
        """The video engine's start-up check (DESIGN.md §46.6), in a worker process of its own. For the real engine it looks at the files, the program and its environment, which
        takes a while the first time (it imports PyTorch there); it loads nothing and makes no clip."""
        try:
            variant = video_registry.info(engine_id).default_variant
        except PipelineError as exc:
            return {"ok": False, "error": exc.as_dict()}
        return await self._probe_subprocess(model_key(VIDEO, engine_id, variant))

    async def _probe_speech_engine(self, engine_id: str) -> dict[str, Any]:
        """One speech engine's start-up check, in a worker process of its own with its own libraries (DESIGN.md §38.3). An engine whose module cannot be
        imported is reported as unavailable without starting a process."""
        try:
            variant = speech_registry.info(engine_id).preset_variant
        except PipelineError as exc:
            return {"ok": False, "error": exc.as_dict()}
        return await self._probe_subprocess(model_key(SPEECH, engine_id, variant))

    def _with_partial(self, run_id: str, row: sqlite3.Row, message: str) -> str:
        if row["mode"] == SPEECH:  # say where it stopped, remember why on that piece, and say what was kept (DESIGN.md §38.6 item 6)
            where = self.speech.mark_failed_piece(run_id, message)
            totals = self.speech.store.totals([run_id])[run_id]
            if where:
                message += f" It stopped in part {where[0] + 1}, paragraph {where[1] + 1}."
            if totals["made"]:
                message += f" {totals['made']} of {totals['pieces']} paragraphs were made and kept; Continue makes the rest."
            return message
        music = row["mode"] == "music"
        done = len((self.db.tracks_for_runs if music else self.db.images_for_runs)([run_id])[run_id])
        if done:
            message += f" {done} of {row['num_images']} {'track(s)' if music else 'image(s)'} were finished and kept."
        return message

    async def _accept_track(self, row: sqlite3.Row, event: dict[str, Any]) -> None:
        run_id = row["id"]
        idx = int(event["idx"])
        path = self.storage.accept_worker_audio(str(event["path"]), run_id)
        info = await asyncio.to_thread(wavfile.read_wav, path)  # what the file itself says: its length, rate and size
        self.db.add_track({
            "id": secrets.token_hex(16),
            "run_id": run_id,
            "idx": idx,
            "seed": int(event["seed"]),
            "seconds": round(info.seconds, 3),
            "sample_rate": info.sample_rate,
            "channels": info.channels,
            "bytes": info.bytes,
            "path": self.storage.rel(path),
            "created_at": utcnow(),
        })
        self._publish_run(run_id)

    async def _accept_image(self, row: sqlite3.Row, event: dict[str, Any]) -> None:
        run_id = row["id"]
        idx = int(event["idx"])
        path = self.storage.accept_worker_image(str(event["path"]), run_id)
        local = self._local_edit_of(row)
        master = None
        if local is not None:  # what the model drew outside the marked region is thrown away: the picture kept is the original with the model's work put in through the mask (§48.3)
            master = await asyncio.to_thread(self._compose_local, row, local, path)
        info = await asyncio.to_thread(self.storage.image_info, path)
        thumb = await asyncio.to_thread(self.storage.make_thumbnail, path, run_id, idx)
        self.db.add_image({
            "id": secrets.token_hex(16),
            "run_id": run_id,
            "kind": "output",
            "idx": idx,
            "seed": int(event["seed"]),
            "width": master.width if master is not None else info.width,  # a result that has a TIFF master is the master's size (the PNG is its preview, §49.4)
            "height": master.height if master is not None else info.height,
            "has_alpha": int(info.has_alpha),
            "bytes": info.bytes,
            "path": self.storage.rel(path),
            "thumb_path": self.storage.rel(thumb),
            "created_at": utcnow(),
        })
        self._publish_run(run_id)

    def _finish(self, run_id: str, status: str, error: Optional[str] = None, hint: Optional[str] = None) -> None:
        self.db.finish_run(run_id, status, utcnow(), error, hint)
        if status == "failed":
            log.warning("run %s failed: %s", run_id, error)
        self._progress.pop(run_id, None)
        self._cancel_requested.discard(run_id)
        if self._current == run_id:
            self._current = None
        self._publish_run(run_id)
        self._publish_queue()

    def _job_for(self, row: sqlite3.Row) -> dict[str, Any]:
        if row["mode"] == SPEECH:  # the next part of a reading (DESIGN.md §38.6)
            job = self.speech.job_for(row)
            if job is None:
                raise ValueError("There is nothing left to make in this reading.")
            return job
        if row["mode"] == VIDEO:  # one clip (DESIGN.md §46.6): the engine writes engine-out.mp4 in the run's video folder, and the picture it starts from (made its size) is beside it
            options = json.loads(row["options_json"])
            start = options.get("start")
            width, height = self.video.info().make_size(row["width"], row["height"])  # HD 1920x1080 is made 1920x1088 and trimmed when the clip is taken in (service.accept_clip)
            return {
                "run_id": row["id"], "engine": options["engine"], "variant": options["variant"], "prompt": row["effective_prompt"], "width": width, "height": height,
                "num_frames": options["frames"], "fps": options["fps"], "seed": row["seed"], "out": f"video/{row['id']}/{CLIP_NAME}",
                "images": [{"path": self.storage.rel(self.storage.video_dir(row["id"]) / "start.png"), "frame": start["frame"], "strength": start["strength"]}] if start else [],
            }
        if row["mode"] == "music":
            options = json.loads(row["options_json"])
            return {
                "run_id": row["id"],
                "mode": "music",
                "prompt": row["effective_prompt"],
                "lyrics": row["lyrics"] or P.INSTRUMENTAL_LYRICS,  # instrumental when the user wrote none
                "duration": options.get("duration") or P.MUSIC_DEFAULT_SECONDS,
                "steps": row["steps"],
                "seeds": seeds_mod.seeds_for(row["seed"], row["num_images"], spread=bool(options.get("seed_spread", False))),  # by the rule the run recorded (§57), as for pictures
                "model_id": row["model_id"],
            }
        inputs = self.db.inputs_for_runs([row["id"]])[row["id"]]
        local = self._local_edit_of(row)
        if local is not None:
            # the model never sees the mask: it is sent the picture with the region outlined in place of the picture, and the other pictures as they are (§48.3)
            paths = [self.storage.rel(self._marked_path(row["id"])) if item["position"] == local["base"] else item["path"] for item in inputs if item["role"] != "mask"]
        else:
            paths = [item["path"] for item in inputs]  # relative to the data folder, in the model's order
        options = json.loads(row["options_json"])
        return {
            "run_id": row["id"],
            "mode": row["mode"],
            "prompt": row["effective_prompt"],
            "negative_prompt": row["negative_prompt"],
            "width": row["width"],
            "height": row["height"],
            "steps": row["steps"],
            "cfg_scale": row["cfg_scale"],
            # The pictures' (and a vector run's drawings') seeds, by the rule the run RECORDED (DESIGN.md §57): a run made since 1.32 says `seed_spread: true`; a run made before has no such record and keeps
            # `seed`, `seed + 1`, ... even if it waits in the queue across the upgrade, so that nothing queued changes under its owner.
            "seeds": seeds_mod.seeds_for(row["seed"], row["num_images"], spread=bool(options.get("seed_spread", False))),
            "transparent": bool(row["transparent"]),
            "model_id": row["model_id"],
            "input_paths": paths,
            "resolution": options.get("resolution"),
        }

    # ------------------------------------------------------------ events
    def _publish_run(self, run_id: str) -> None:
        payload = self.payload(run_id)
        if payload is None:
            return
        if payload.get("hidden"):  # a sample or a voice design is not history: the page hears of it as a `speech.job`, and the history never sees it
            row = self.speech.store.hidden_job(run_id)
            if row is not None:
                self.bus.publish("speech.job", self.speech.voices.job_status(row))
            return
        self.bus.publish("run.updated", payload)

    def _family_id_of(self, run_id: str) -> Optional[str]:
        """The first run of the family a run belongs to (DESIGN.md §43.4), or None for a run that is not a variation (or is not there)."""
        row = self.db.get_run(run_id)
        return row["family_id"] if row is not None else None

    def _publish_family_of(self, family_id: Optional[str]) -> None:
        """A family's first run shows how many variations it has, which changes when a variation is made, binned, restored or deleted for good: it is published again, so that an open
        page's Variations (n) chip follows (without this the chip appeared only after a reload, which a browser test found). None, a run that is in no family, has nothing to refresh.
        What this does not cover is the daily clean-up and Empty bin, which can take many runs at once: a count on an open page may be a moment behind after those, and a reload is right."""
        if family_id:
            self._publish_run(family_id)

    async def submit_hidden(self, run: dict[str, Any]) -> dict[str, Any]:
        """Queue the short job behind a sample or a voice design (DESIGN.md §38.4). It goes ahead of waiting readings like a Draft and is not in the history.
        Returns how it stands (`VoiceService.job_status`). Raises QueueFull."""
        outcome = await asyncio.to_thread(self.db.insert_run, run, self.settings.queue_cap)
        if outcome != "ok":
            raise QueueFull(f"The queue is full ({self.settings.queue_cap} jobs waiting). Try again when one finishes.")
        row = self.speech.store.hidden_job(run["id"])
        assert row is not None
        self._publish_queue()
        self._wakeup.set()
        return self.speech.voices.job_status(row)

    async def sweep_speech_temp(self) -> dict[str, int]:
        """Clear away what a voice feature left that was never kept (see `VoiceService.sweep`), and the audiobook files kept past their day, and any half-made one that a
        restart left (see `Audiobooks.sweep`, DESIGN.md §44.4)."""
        removed = await asyncio.to_thread(self.speech.voices.sweep)
        books = await asyncio.to_thread(self.speech.audiobooks.sweep)
        return {**removed, "audiobooks": books["files"], "audiobooks_partial": books["partial"]}

    def _publish_projects(self) -> None:
        """Tell every open page that the projects, or how many runs each holds, changed: each page then asks for the list again (DESIGN.md §32.4).
        The event carries nothing; the list is the page's to read, because its counts depend on nothing but the database."""
        self.bus.publish("projects.changed", {})

    def _publish_queue(self) -> None:
        self.bus.publish("queue.updated", {
            "running": self._current,
            "positions": self.queue_positions(),
            "cap": self.settings.queue_cap,
            "enlarge_waiting": list(self._enlarge_waiting),  # enlargements waiting for the picture that is being made
            "paused": self._queue_paused,
        })

    def _set_worker_state(self, state: str, detail: Optional[str] = None, hint: Optional[str] = None) -> None:
        if state != "loading":  # whatever the way the load ended (ready, failed, unloaded), its progress is over
            self._load_progress = None
            self._load_after = None
        new = {"state": state, "detail": detail, "hint": hint}
        if new != self._worker_state:
            self._worker_state = new
            self.bus.publish("worker.state", self.worker_status())

    def _on_worker_event(self, event: dict[str, Any]) -> None:
        kind = event.get("event")
        if kind in RUN_EVENTS:
            if self._current is not None and event.get("run_id") == self._current:
                self._run_events.put_nowait(event)
            else:
                log.warning("ignoring %s for run %s (current run: %s)", kind, event.get("run_id"), self._current)
        elif kind == "state":
            if event.get("state") == "ready":
                if self._worker.kind == "image" and not self._worker.engine:  # the music worker's info describes music, and another image model's describes it (§52), not what the studio's own can do
                    self._worker_info = event.get("info") or {}
                self._set_worker_state("busy" if self._current else "ready")
                if self._current is None:
                    self._wakeup.set()  # a Load without a run: the idle countdown starts now
            elif event.get("state") == "loading":
                self._set_worker_state("loading")
        elif kind == "load_progress":
            if self._worker_state["state"] == "loading":  # a report that comes after the load is over says nothing any more
                total = event.get("total")
                self._load_progress = {
                    "phase": event.get("phase") if event.get("phase") in ("downloading", "loading") else "loading",
                    "done_bytes": max(0, int(event.get("done") or 0)),
                    "total_bytes": int(total) if isinstance(total, (int, float)) and total > 0 else None,
                    "elapsed_s": max(0.0, float(event.get("elapsed") or 0.0)),
                }
                self.bus.publish("worker.state", self.worker_status())
        elif kind == "load_failed":
            error = event.get("error") or {}
            state = "unavailable" if error.get("kind") == "unavailable" else "error"
            self._set_worker_state(state, error.get("message"), error.get("hint"))
            if self._current is None:
                self._wakeup.set()
        elif kind == "worker_exited":
            if event.get("expected"):
                self._model = None
                self._set_worker_state("unloaded")
            else:
                self._set_worker_state(
                    "error", f"The {event.get('kind', 'image')} worker stopped unexpectedly (exit code {event.get('returncode')}).",
                    WORKER_RESTART_HINT,
                )
            if self._current is not None:
                self._run_events.put_nowait(event)
        elif kind == "hello":
            log.info("%s worker pid %s says hello (%s pipeline)", event.get("kind", "image"), event.get("pid"), event.get("pipeline"))
        elif kind == "protocol_error":
            log.error("%s worker reported a protocol error: %s", self._worker.kind, event.get("message"))
