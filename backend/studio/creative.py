"""The creative features, joined to the rest of the studio (DESIGN.md §53 to §56): looks, the Creative director and Story to screen.

`looks.py`, `director.py` and `story.py` know nothing of the queue, the database or the web: each takes a few narrow ports, so that each is tested alone with scripted stand-ins. This file is the
other half: the real ports (`JobRunPort` over the job manager and the database, `StudioFiles` over the data folder), the object that owns the three services and their background loops
(`Creative`), and the routes.

What the routes protect:
  - **every id from a request is checked before it names a file** (looks, sessions, stories and pictures are all 32 hex digits, `docstore.valid_id`);
  - **a failure of the language model is the same in every route**: 503 with the client's own words and its kind as the code, as Suggest's is (§45.6), never a trace;
  - **one reply at a time from Ollama**: the routes that ask it something take the Prompt builder's slot (§37.3 rule 9), so a look described from pictures waits for a chat in progress and does
    not run beside it;
  - **a session is a run of ordinary picture runs**: nothing here writes a picture; it asks the queue, so every limit and refusal of an ordinary run (a size, a model, a full queue) applies.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image

from . import film as film_mod
from . import looks as looks_mod
from .builder.ollama import OllamaError
from .config import Settings
from .db import Database
from .director import DirectorRefused, DirectorService, QueueFull
from .docstore import DocStore, valid_id
from .jobs import JobManager, QueueFull as JobsQueueFull
from .runspec import RunCreate, RunRequestError, resolve_run
from .story import StoryRefused, StoryService
from .storage import Storage, StorageError

log = logging.getLogger("studio.creative")


def _error(status: int, detail: str, code: str, hint: Optional[str] = None) -> JSONResponse:
    content: dict[str, Any] = {"detail": detail, "code": code}
    if hint:
        content["hint"] = hint
    return JSONResponse(status_code=status, content=content)


def _ollama_error(exc: OllamaError) -> JSONResponse:
    return _error(503, exc.message, exc.kind, exc.hint)


# ------------------------------------------------------------------------------------------------------------------------------------- the real ports
class JobRunPort:
    """The picture runs of a session, made through the studio's own queue (`director.RunPort`)."""

    def __init__(self, settings: Settings, db: Database, storage: Storage, jobs: JobManager):
        self.settings, self.db, self.storage, self.jobs = settings, db, storage, jobs

    async def make(self, prompt: str, negative: str, image_model: str, aspect: str, seed: int) -> str:
        """Queue one picture at the model's own size for `aspect` and its usual steps. Raises `QueueFull` (try again later) or `DirectorRefused` (the request will never be accepted)."""
        registry = self.settings.image_registry()
        model = registry.info(image_model)
        width, height = model.aspect_ratios.get(aspect) or model.default_size
        options: dict[str, Any] = {"width": width, "height": height, "seed": seed % 2**32, "negative_prompt": negative or None}
        if image_model:
            options["image_model"] = image_model
        try:
            resolved = resolve_run(RunCreate.model_validate({"mode": "generate", "prompt": prompt, "options": options}), self.settings)
        except RunRequestError as exc:
            raise DirectorRefused(422, "run_refused", "; ".join(error[1] for error in exc.errors)) from exc
        try:
            made = await self.jobs.submit(resolved)
        except JobsQueueFull as exc:
            raise QueueFull() from exc
        return made["id"]

    def status(self, run_id: str) -> dict[str, Any]:
        row = self.db.get_run(run_id)
        if row is None or row["deleted_at"] is not None:
            return {"status": "canceled", "image_id": None, "error": "The run is gone."}
        image_id = None
        if row["status"] == "done":
            pictures = self.db.images_for_runs([run_id]).get(run_id, [])
            image_id = pictures[0]["id"] if pictures else None
        return {"status": row["status"], "image_id": image_id, "error": row["error_message"]}

    def picture(self, image_id: str) -> Optional[bytes]:
        try:
            row = self.db.get_image(image_id)
            return None if row is None else self.storage.abs(row["path"]).read_bytes()
        except (OSError, StorageError):
            return None

    async def cancel(self, run_id: str) -> None:
        try:
            await self.jobs.cancel(run_id)
        except Exception:  # noqa: BLE001  (a run that is already over, or gone, is what Cancel was after)
            log.info("run %s could not be cancelled (it has probably ended)", run_id)

    async def keep(self, run_id: str) -> None:
        try:
            await self.jobs.set_pinned(run_id, True)
        except Exception as exc:  # noqa: BLE001  (a run already kept by a project, or gone: the rest of the best are still kept)
            log.info("run %s could not be kept (%s)", run_id, exc)


class StudioFiles:
    """Where the studio's files are, for a story (`story.StoryPort`)."""

    def __init__(self, db: Database, storage: Storage, data_dir: Path):
        self.db, self.storage, self.data_dir = db, storage, data_dir

    def picture_path(self, image_id: str) -> Optional[Path]:
        row = self.db.get_image(image_id) if valid_id(image_id) else None
        if row is None or row["deleted_at"] is not None:
            return None
        try:
            path = self.storage.abs(row["path"])
        except StorageError:
            return None
        return path if path.is_file() else None

    def picture_size(self, image_id: str) -> Optional[tuple[int, int]]:
        row = self.db.get_image(image_id) if valid_id(image_id) else None
        return None if row is None else (row["width"], row["height"])

    def track_path(self, run_id: str) -> Optional[Path]:
        """The first finished track of a music run that is not in the bin."""
        if not valid_id(run_id):
            return None
        run = self.db.get_run(run_id)
        if run is None or run["mode"] != "music" or run["status"] != "done" or run["deleted_at"] is not None:
            return None
        tracks = self.db.tracks_for_runs([run_id]).get(run_id, [])
        if not tracks:
            return None
        try:
            path = self.storage.abs(tracks[0]["path"])
        except StorageError:
            return None
        return path if path.is_file() else None

    def film_path(self, story_id: str) -> Path:
        if not valid_id(story_id):
            raise ValueError(f"{story_id!r} is not a story id.")
        return self.data_dir / "story-films" / story_id / "film.mp4"


def picture_for_model(data: bytes) -> str:
    """A picture as a vision model is shown it: at most JUDGE_SIDE on its long side, a JPEG, base64 (the same preparation the judge's pictures get)."""
    from .director import shrink

    return shrink(data)


def creative_limits() -> dict[str, Any]:
    """The numbers the Director's and the Story's forms keep to, which are the services' own (so the page never has a number of its own to keep in step)."""
    from . import director as D
    from . import story as S

    return {"director": {"directions": {"min": D.DIRECTIONS_MIN, "max": D.DIRECTIONS_MAX, "default": D.DIRECTIONS_DEFAULT}, "rounds": {"min": D.ROUNDS_MIN, "max": D.ROUNDS_MAX, "default": D.ROUNDS_DEFAULT},
                         "keep": {"min": D.KEEP_MIN, "max": D.KEEP_MAX, "default": D.KEEP_DEFAULT}, "goal_chars": D.GOAL_MAX},
            "story": {"scenes": {"min": film_mod.SCENES_MIN, "max": film_mod.SCENES_MAX, "default": film_mod.SCENES_DEFAULT},
                      "seconds": {"min": film_mod.SECONDS_MIN, "max": film_mod.SECONDS_MAX, "default": film_mod.SECONDS_DEFAULT},
                      "fade": {"min": film_mod.FADE_MIN, "max": film_mod.FADE_MAX, "default": film_mod.FADE_DEFAULT}, "motions": list(film_mod.MOTIONS), "motion_default": film_mod.MOTION_DEFAULT,
                      "idea_chars": S.IDEA_MAX}}


# ------------------------------------------------------------------------------------------------------------------------------------- the three services
class Creative:
    """The looks, the Creative director and Story to screen, with the background loops of the last two."""

    def __init__(self, settings: Settings, db: Database, storage: Storage, jobs: JobManager, builder: Any):
        self.looks = looks_mod.LookStore(DocStore(settings.data_dir / "looks"))
        runs = JobRunPort(settings, db, storage, jobs)
        self.files = StudioFiles(db, storage, settings.data_dir)
        registry = settings.image_registry()
        self.director = DirectorService(DocStore(settings.data_dir / "director"), builder, runs, self.looks, image_models=registry)
        self.story = StoryService(DocStore(settings.data_dir / "story"), builder, runs, self.files, self.looks,
                                  lambda pictures, out, plan, soundtrack: film_mod.make_film(settings.video_ffmpeg, pictures, out, plan, soundtrack), image_models=registry)
        self._tasks: list[asyncio.Task] = []

    def status(self) -> dict[str, Any]:
        """`capabilities.creative`, from what is already known (it never calls Ollama): whether the director and the story can work here, and the numbers their forms keep to."""
        return {"looks": {"max": looks_mod.LOOKS_MAX, "name_chars": looks_mod.NAME_MAX, "text_chars": looks_mod.TEXT_MAX, "pictures": looks_mod.PICTURES_MAX},
                "director": {**self.director.available(ask=False), **creative_limits()["director"]}, "story": {**self.story.available(), **creative_limits()["story"]}}

    async def start(self) -> None:
        self._tasks = [asyncio.create_task(self.director.run_forever(), name="creative-director"), asyncio.create_task(self.story.run_forever(), name="story-to-screen")]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._tasks = []


# ------------------------------------------------------------------------------------------------------------------------------------- the routes
def make_router() -> APIRouter:
    router = APIRouter()

    def creative_of(request: Request) -> Creative:
        return request.app.state.creative

    # ---------------------------------------------------------------- looks (DESIGN.md §53)
    @router.get("/api/looks")
    async def list_looks(request: Request) -> Any:
        return {"looks": await asyncio.to_thread(creative_of(request).looks.all)}

    @router.post("/api/looks", status_code=201)
    async def create_look(request: Request) -> Any:
        clean, problems = looks_mod.check_look(await _body(request))
        if problems:
            return _problems(problems)
        try:
            return await asyncio.to_thread(creative_of(request).looks.create, clean)
        except looks_mod.LookRefused as exc:
            return _error(exc.status, exc.message, exc.code)

    @router.put("/api/looks/{look_id}")
    async def change_look(look_id: str, request: Request) -> Any:
        if not valid_id(look_id):
            return _error(404, "Look not found.", "not_found")
        clean, problems = looks_mod.check_look(await _body(request))
        if problems:
            return _problems(problems)
        changed = await asyncio.to_thread(creative_of(request).looks.update, look_id, clean)
        return changed if changed is not None else _error(404, "Look not found.", "not_found")

    @router.delete("/api/looks/{look_id}")
    async def delete_look(look_id: str, request: Request) -> Any:
        if not valid_id(look_id) or not await asyncio.to_thread(creative_of(request).looks.delete, look_id):
            return _error(404, "Look not found.", "not_found")
        return {"deleted": look_id}

    @router.post("/api/looks/describe")
    async def describe_look(request: Request) -> Any:
        """Ask the vision model for the style and the character of up to four pictures (their ids): the answer is for the person to read, edit and save; nothing is stored."""
        body = await _body(request)
        ids = body.get("image_ids") if isinstance(body, dict) else None
        if not isinstance(ids, list) or not 1 <= len(ids) <= looks_mod.PICTURES_MAX or not all(valid_id(item) for item in ids):
            return _error(422, f"Choose one to {looks_mod.PICTURES_MAX} pictures.", "bad_pictures")
        builder = request.app.state.builder
        if not (builder.fake or builder.configured):
            return _error(409, "Describing a look needs the Prompt builder's Ollama.", "builder_not_set_up", "Set STUDIO_OLLAMA_URL.")
        creative = creative_of(request)
        shown = []
        for image_id in dict.fromkeys(ids):
            data = await asyncio.to_thread(creative.director.runs.picture, image_id)
            if data is None:
                return _error(404, "One of the pictures is not there.", "not_found")
            shown.append(await asyncio.to_thread(picture_for_model, data))
        try:
            async with request.app.state.builder_slots.hold():
                return await asyncio.to_thread(looks_mod.describe, builder, shown)
        except OllamaError as exc:
            return _ollama_error(exc)

    # ---------------------------------------------------------------- the Creative director (DESIGN.md §54)
    @router.get("/api/director")
    async def list_sessions(request: Request) -> Any:
        director = creative_of(request).director
        status = await asyncio.to_thread(director.available)
        return {**status, "sessions": [director.view(doc) for doc in await asyncio.to_thread(director.store.all)]}

    @router.post("/api/director", status_code=201)
    async def start_session(request: Request) -> Any:
        director = creative_of(request).director
        try:
            doc = await asyncio.to_thread(director.create, await _body(request))
        except DirectorRefused as exc:
            return _error(exc.status, exc.message, exc.code, exc.hint)
        return director.view(doc)

    @router.get("/api/director/{doc_id}")
    async def get_session(doc_id: str, request: Request) -> Any:
        director = creative_of(request).director
        doc = director.store.get(doc_id)
        return director.view(doc) if doc is not None else _error(404, "Session not found.", "not_found")

    @router.post("/api/director/{doc_id}/cancel")
    async def cancel_session(doc_id: str, request: Request) -> Any:
        director = creative_of(request).director
        doc = await director.cancel(doc_id)
        return director.view(doc) if doc is not None else _error(404, "Session not found.", "not_found")

    @router.post("/api/director/{doc_id}/keep")
    async def keep_best(doc_id: str, request: Request) -> Any:
        kept = await creative_of(request).director.keep_best(doc_id)
        return {"kept": kept} if kept is not None else _error(404, "Session not found.", "not_found")

    @router.delete("/api/director/{doc_id}")
    async def delete_session(doc_id: str, request: Request) -> Any:
        director = creative_of(request).director
        doc = director.store.get(doc_id)
        if doc is None:
            return _error(404, "Session not found.", "not_found")
        if doc["status"] in ("planning", "making", "judging"):
            await director.cancel(doc_id)
        director.delete(doc_id)
        return {"deleted": doc_id}

    # ---------------------------------------------------------------- Story to screen (DESIGN.md §56)
    @router.get("/api/stories")
    async def list_stories(request: Request) -> Any:
        story = creative_of(request).story
        return {**story.available(), "stories": [story.view(doc) for doc in await asyncio.to_thread(story.store.all)]}

    @router.post("/api/stories", status_code=201)
    async def start_story(request: Request) -> Any:
        story = creative_of(request).story
        try:
            doc = await asyncio.to_thread(story.create, await _body(request))
        except StoryRefused as exc:
            return _error(exc.status, exc.message, exc.code, exc.hint)
        return story.view(doc)

    @router.get("/api/stories/{doc_id}")
    async def get_story(doc_id: str, request: Request) -> Any:
        story = creative_of(request).story
        doc = story.store.get(doc_id)
        return story.view(doc) if doc is not None else _error(404, "Story not found.", "not_found")

    @router.post("/api/stories/{doc_id}/cancel")
    async def cancel_story(doc_id: str, request: Request) -> Any:
        story = creative_of(request).story
        doc = await story.cancel(doc_id)
        return story.view(doc) if doc is not None else _error(404, "Story not found.", "not_found")

    @router.delete("/api/stories/{doc_id}")
    async def delete_story(doc_id: str, request: Request) -> Any:
        story = creative_of(request).story
        doc = story.store.get(doc_id)
        if doc is None:
            return _error(404, "Story not found.", "not_found")
        if doc["status"] in ("planning", "making", "assembling"):
            await story.cancel(doc_id)
        story.delete(doc_id)
        return {"deleted": doc_id}

    @router.get("/api/stories/{doc_id}/film")
    async def story_film(doc_id: str, request: Request, download: bool = False) -> Any:
        creative = creative_of(request)
        doc = creative.story.store.get(doc_id) if valid_id(doc_id) else None
        if doc is None or doc.get("film") is None:
            return _error(404, "The film is not there.", "not_found")
        path = creative.files.film_path(doc_id)
        if not path.is_file():
            return _error(404, "The film is not there.", "not_found")
        name = "".join(ch if ch.isalnum() or ch in " -_" else "" for ch in (doc.get("title") or "film")).strip()[:60] or "film"
        return FileResponse(path, media_type="video/mp4", filename=f"{name}.mp4" if download else None, headers={"Cache-Control": "private, max-age=3600"})

    return router


async def _body(request: Request) -> Any:
    try:
        return await request.json()
    except ValueError:
        return None


def _problems(problems: list[tuple[str, str]]) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": [{"loc": ["body", field], "msg": message, "type": "value_error"} for field, message in problems], "code": "bad_look"})
