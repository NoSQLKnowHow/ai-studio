"""Story to screen (DESIGN.md §56): an idea becomes a short film.

One session is one idea. What happens, in order:

  1. **Storyboard.** The Prompt builder's language model reads the idea and writes a short story as a few *scenes*: a title, a one-sentence caption and a full picture prompt for each. It is told to
     describe every character and place that comes back in the SAME words in every scene, so that the pictures look like the same people in the same world (a **look** from §53, if one is
     chosen, is added to every prompt by the studio on top of that).
  2. **Pictures.** One ordinary picture run per scene, in the ordinary queue, **all with the same seed** (the same seed is not the same picture when the words differ, but it is the same roll of the
     dice, and it keeps the pictures of one story closer to each other). A scene whose picture fails is tried once more with another seed; a second failure ends the story, and the pictures that
     were made stay in the history.
  3. **The film.** `film.py`: each picture held for a few seconds with a slow move, joined by cross-fades, and, if you chose a track you already made, that music under it, cut to the length and
     faded. One MP4 in the studio's data folder, played on the page and downloaded from it.

What it is not: it makes no clips (the Video tab does that, §46), no speech, and no captions burned into the film (the captions are on the page, beside it). Nothing is deleted or kept without a
press. The session is a document that is advanced one step at a time and saved after each, as the Creative director's is (§54), so a restart of the studio carries it on.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from . import film as film_mod
from .builder.ollama import OllamaError
from .director import PROMPT_MAX, TITLE_MAX, QueueFull, RunPort, _clean
from .docstore import DocStore, valid_id
from .looks import LookStore, compose, now

log = logging.getLogger("studio.story")

IDEA_MAX = 2000
CAPTION_MAX = 160
STORIES_MAX = 40
TICK_SECONDS = 1.0
RETRIES = 2

ACTIVE = frozenset({"planning", "making", "assembling"})
FINISHED = frozenset({"done", "failed", "canceled"})
RUN_ENDED = frozenset({"done", "failed", "canceled"})


class StoryRefused(Exception):
    """A story that cannot be started or changed. `status` and `code` are the response's."""

    def __init__(self, status: int, code: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.status, self.code, self.message, self.hint = status, code, message, hint


STORY_INSTRUCTIONS = (
    "You are a storyboard artist. A person gives you an idea for a short film made of still pictures. Write it as a story in scenes, in order, each one a single picture. For each scene write a "
    "`title` (up to six words), a `caption` (one sentence saying what happens, up to 140 characters) and a `prompt`: a complete description of the picture to make, in plain concrete sentences "
    "about what is seen (subject, setting, light, colour, composition). IMPORTANT: every character, creature or place that appears in more than one scene must be described in exactly the same "
    "words each time (age, build, hair, clothes, colours), so that the pictures show the same people; keep one visual style through all the scenes. Never put text, names of artists or brands in "
    "a prompt. Add a `negative` only if something clearly should not appear (otherwise an empty string). Also give the film a short `title`. Answer with JSON only."
)


def story_schema(count: int) -> dict[str, Any]:
    scene = {"type": "object", "properties": {"title": {"type": "string"}, "caption": {"type": "string"}, "prompt": {"type": "string"}, "negative": {"type": "string"}},
             "required": ["title", "caption", "prompt"]}
    return {"type": "object", "properties": {"title": {"type": "string"}, "scenes": {"type": "array", "items": scene, "maxItems": count}}, "required": ["title", "scenes"]}


def story_messages(idea: str, count: int, look: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    lines = [f"The idea: {idea.strip()}", f"Write {count} scenes."]
    if look is not None:
        lines.insert(1, "Every picture will also be made in this look, which the studio adds to each prompt, so do not repeat it and do not contradict it: "
                        + " ".join(piece for piece in (str(look.get("character", "")).strip(), str(look.get("style", "")).strip()) if piece))
    return [{"role": "system", "content": STORY_INSTRUCTIONS}, {"role": "user", "content": "\n".join(lines)}]


def read_story(text: str, count: int) -> tuple[str, list[dict[str, str]]]:
    """The film's title and its scenes in the model's answer, cleaned and cut; a scene without a prompt is dropped; at most `count`. An answer that is not the asked shape, or that leaves fewer than
    two scenes (a film needs two pictures to cross-fade), raises `OllamaError('bad_answer')`."""
    try:
        data = json.loads(text)
        raw = data["scenes"]
        if not isinstance(raw, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise OllamaError("bad_answer", "The model's answer could not be read as a story.", "Try again.") from None
    scenes = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        prompt = _clean(item.get("prompt"), PROMPT_MAX)
        if not prompt:
            continue
        scenes.append({"title": _clean(item.get("title"), TITLE_MAX) or f"Scene {len(scenes) + 1}", "caption": _clean(item.get("caption"), CAPTION_MAX), "prompt": prompt,
                       "negative": _clean(item.get("negative"), PROMPT_MAX)})
    if len(scenes) < film_mod.SCENES_MIN:
        raise OllamaError("bad_answer", "The model did not write enough scenes for a film.", "Try again, or say more about the story.")
    return _clean(data.get("title"), TITLE_MAX) or "Untitled", scenes[:count]


class StoryPort(Protocol):
    """What the story needs besides runs: the picture files, the music track, and where the film goes."""

    def picture_path(self, image_id: str) -> Optional[Path]: ...

    def picture_size(self, image_id: str) -> Optional[tuple[int, int]]: ...

    def track_path(self, run_id: str) -> Optional[Path]:
        """The first finished track of a music run, or None."""

    def film_path(self, story_id: str) -> Path: ...


FilmMaker = Callable[[list[Path], Path, film_mod.FilmPlan, Optional[Path]], int]


class StoryService:
    def __init__(self, store: DocStore, builder: Any, runs: RunPort, files: StoryPort, looks: LookStore, make: FilmMaker, *, image_models: Any = None):
        self.store, self.builder, self.runs, self.files, self.looks, self._make_film = store, builder, runs, files, looks, make
        self._image_models = image_models
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------------------------------------------------------- starting
    def available(self) -> dict[str, Any]:
        if not (self.builder.fake or self.builder.configured):
            return {"available": False, "reason": "Story to screen needs the Prompt builder's Ollama. Set STUDIO_OLLAMA_URL."}
        return {"available": True, "reason": None}

    def check(self, body: Any) -> dict[str, Any]:
        """The options of a new story, checked. Raises StoryRefused."""
        if not isinstance(body, dict):
            raise StoryRefused(422, "bad_request", "A story needs an idea.")
        idea = " ".join(str(body.get("idea", "")).split())
        if not idea:
            raise StoryRefused(422, "no_idea", "Say what the story is about.")
        if len(idea) > IDEA_MAX:
            raise StoryRefused(422, "idea_too_long", f"The idea is {len(idea)} characters; the limit is {IDEA_MAX}.")
        scenes = body.get("scenes", film_mod.SCENES_DEFAULT)
        if isinstance(scenes, bool) or not isinstance(scenes, int) or not film_mod.SCENES_MIN <= scenes <= film_mod.SCENES_MAX:
            raise StoryRefused(422, "bad_scenes", f"A film has {film_mod.SCENES_MIN} to {film_mod.SCENES_MAX} scenes.")
        numbers = {}
        for key, low, high, default in (("seconds", film_mod.SECONDS_MIN, film_mod.SECONDS_MAX, film_mod.SECONDS_DEFAULT), ("fade", film_mod.FADE_MIN, film_mod.FADE_MAX, film_mod.FADE_DEFAULT)):
            value = body.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise StoryRefused(422, f"bad_{key}", f"{key.capitalize()} must be a number from {low:g} to {high:g}.")
            numbers[key] = float(value)
        if numbers["fade"] * 2 >= numbers["seconds"]:
            raise StoryRefused(422, "bad_fade", f"The cross-fade ({numbers['fade']:g} s) must be less than half the time a picture is shown ({numbers['seconds']:g} s).")
        motion = body.get("motion", film_mod.MOTION_DEFAULT)
        if motion not in film_mod.MOTIONS:
            raise StoryRefused(422, "bad_motion", f"The move is one of: {', '.join(film_mod.MOTIONS)}.")
        image_model = body.get("image_model") or ""
        aspect = body.get("aspect") or "16:9"
        if self._image_models is not None:
            try:
                model = self._image_models.info(image_model)
            except Exception as exc:  # noqa: BLE001  (the registry's own words)
                raise StoryRefused(422, "unknown_model", str(exc)) from exc
            if aspect not in model.aspect_ratios:
                raise StoryRefused(422, "bad_aspect", f"{model.name} has no shape {aspect!r}; it has: {', '.join(model.aspect_ratios)}.")
            if model.is_default:
                image_model = ""
        look_id = body.get("look_id") or None
        if look_id is not None and (not valid_id(look_id) or self.looks.get(look_id) is None):
            raise StoryRefused(422, "unknown_look", "That look is not there any more.")
        music = body.get("music_run_id") or None
        if music is not None and (not valid_id(music) or self.files.track_path(music) is None):
            raise StoryRefused(422, "unknown_track", "That music track is not there, or is not finished.")
        return {"idea": idea, "scenes": scenes, **numbers, "motion": motion, "image_model": image_model, "aspect": aspect, "look_id": look_id, "music_run_id": music}

    def create(self, body: Any) -> dict[str, Any]:
        state = self.available()
        if not state["available"]:
            raise StoryRefused(409, "story_unavailable", state["reason"] or "Story to screen cannot work here.")
        options = self.check(body)
        if len(self.store.all()) >= STORIES_MAX:
            raise StoryRefused(409, "too_many_stories", f"You have {STORIES_MAX} stories, which is as many as the studio keeps. Delete one first.")
        doc_id = self.store.new_id()
        doc = {"id": doc_id, "created_at": now(), "updated_at": now(), "kind": "story", "idea": options["idea"], "title": "", "options": {k: v for k, v in options.items() if k != "idea"},
               "status": "planning", "message": "Writing the story…", "error": None, "scenes": [], "film": None, "retries": 0, "seed": secrets.randbelow(2**31)}
        self.store.put(doc_id, doc)
        return doc

    def delete(self, doc_id: str) -> bool:
        """Delete a story and its film (the pictures stay in the history: they are ordinary runs)."""
        removed = self.store.delete(doc_id)
        if removed and valid_id(doc_id):
            shutil.rmtree(self.files.film_path(doc_id).parent, ignore_errors=True)
        return removed

    async def cancel(self, doc_id: str) -> Optional[dict[str, Any]]:
        async with self._lock:
            doc = self.store.get(doc_id)
            if doc is None:
                return None
            if doc["status"] in FINISHED:
                return doc
            for scene in doc["scenes"]:
                if scene.get("run_id") and scene["state"] in ("making", "waiting"):
                    await self.runs.cancel(scene["run_id"])
            doc.update(status="canceled", message="Stopped. The pictures that were made are in the history.", updated_at=now())
            self.store.put(doc_id, doc)
            return doc

    # ---------------------------------------------------------------------------------------------------------------- the loop
    async def tick(self) -> int:
        advanced = 0
        for doc in self.store.all():
            if doc.get("kind") == "story" and doc["status"] in ACTIVE:
                async with self._lock:
                    fresh = self.store.get(doc["id"])
                    if fresh is not None and fresh["status"] in ACTIVE:
                        await self._advance(fresh)
                        advanced += 1
        return advanced

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001  (one story that goes wrong must not stop the others, or the studio)
                log.exception("Story to screen's step failed")
            await asyncio.sleep(TICK_SECONDS)

    def _save(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = now()
        self.store.put(doc["id"], doc)

    async def _advance(self, doc: dict[str, Any]) -> None:
        try:
            if doc["status"] == "planning":
                await self._plan(doc)
            elif doc["status"] == "making":
                await self._make(doc)
            elif doc["status"] == "assembling":
                await self._assemble(doc)
        except OllamaError as exc:
            doc["retries"] = doc.get("retries", 0) + 1
            if doc["retries"] >= RETRIES:
                doc.update(status="failed", message="The story could not be written.", error={"message": exc.message, "hint": exc.hint})
            else:
                doc["message"] = f"The model did not answer well ({exc.message}). Trying again…"
            self._save(doc)

    # ---------------------------------------------------------------------------------------------------------------- one step each
    async def _plan(self, doc: dict[str, Any]) -> None:
        options = doc["options"]
        look = self.looks.get(options.get("look_id"))
        messages = story_messages(doc["idea"], options["scenes"], look)
        model = self.builder.model_for(False)

        def ask() -> str:
            call = self.builder.chat(model, messages, think=False, schema=story_schema(options["scenes"]))
            return "".join(piece.text for piece in call if piece.kind == "content")

        title, scenes = read_story(await asyncio.to_thread(ask), options["scenes"])
        doc["title"] = title
        doc["scenes"] = [{"n": number, "title": scene["title"], "caption": scene["caption"], "prompt": scene["prompt"], "negative": scene["negative"], "state": "waiting",
                          "run_id": None, "image_id": None, "error": None, "tries": 0} for number, scene in enumerate(scenes, 1)]
        doc.update(status="making", message=f"Making {len(scenes)} pictures…", retries=0)
        self._save(doc)

    async def _make(self, doc: dict[str, Any]) -> None:
        options = doc["options"]
        look = self.looks.get(options.get("look_id"))
        for scene in doc["scenes"]:
            if scene["state"] == "waiting":
                try:
                    scene["run_id"] = await self.runs.make(compose(scene["prompt"], look), scene["negative"], options["image_model"], options["aspect"], doc["seed"] + 1000 * scene["tries"])
                    scene["state"] = "making"
                    scene["tries"] += 1
                except QueueFull:
                    break
                except Exception as exc:  # noqa: BLE001  (a refusal that will never work: the story cannot be made)
                    scene.update(state="failed", error=getattr(exc, "message", None) or str(exc))
        for scene in doc["scenes"]:
            if scene["state"] == "making":
                seen = self.runs.status(scene["run_id"])
                if seen["status"] == "done" and seen.get("image_id"):
                    scene.update(state="made", image_id=seen["image_id"], error=None)
                elif seen["status"] in RUN_ENDED:
                    reason = seen.get("error") or ("Cancelled." if seen["status"] == "canceled" else "The picture could not be made.")
                    if scene["tries"] < 2 and seen["status"] == "failed":  # one more try, with another seed
                        scene.update(state="waiting", run_id=None, error=reason)
                    else:
                        scene.update(state="failed", error=reason)
        failed = [scene for scene in doc["scenes"] if scene["state"] == "failed"]
        if failed:
            for scene in doc["scenes"]:
                if scene["state"] in ("waiting", "making") and scene.get("run_id"):
                    await self.runs.cancel(scene["run_id"])
            doc.update(status="failed", message=f"Scene {failed[0]['n']} ({failed[0]['title']}) could not be made.",
                       error={"message": failed[0]["error"] or "The picture could not be made.", "hint": "The pictures that were made are in the history. Try the story again."})
        elif all(scene["state"] == "made" for scene in doc["scenes"]):
            doc.update(status="assembling", message="Putting the film together…")
        else:
            made = sum(1 for scene in doc["scenes"] if scene["state"] == "made")
            doc["message"] = f"Making the pictures: {made} of {len(doc['scenes'])}…"
        self._save(doc)

    async def _assemble(self, doc: dict[str, Any]) -> None:
        options = doc["options"]
        paths = [self.files.picture_path(scene["image_id"]) for scene in doc["scenes"]]
        if any(path is None for path in paths):
            doc.update(status="failed", message="A picture of the story is gone.", error={"message": "One of the pictures was deleted before the film was made.", "hint": "Make the story again."})
            self._save(doc)
            return
        size = self.files.picture_size(doc["scenes"][0]["image_id"]) or (1280, 720)
        soundtrack = self.files.track_path(options["music_run_id"]) if options.get("music_run_id") else None
        out = self.files.film_path(doc["id"])
        try:
            plan = film_mod.plan(size, len(paths), options["seconds"], options["fade"], options["motion"])
            nbytes = await asyncio.to_thread(self._make_film, [p for p in paths if p is not None], out, plan, soundtrack)
        except film_mod.FilmError as exc:
            doc.update(status="failed", message="The film could not be made.", error={"message": exc.message, "hint": exc.hint})
            self._save(doc)
            return
        doc["film"] = {"seconds": round(plan.total, 2), "width": plan.width, "height": plan.height, "bytes": nbytes, "music": bool(soundtrack)}
        doc.update(status="done", message=f"The film is {plan.total:.0f} seconds long, {len(paths)} pictures{' and music' if soundtrack else ''}.")
        self._save(doc)

    # ---------------------------------------------------------------------------------------------------------------- what the page is shown
    def view(self, doc: dict[str, Any]) -> dict[str, Any]:
        look = self.looks.get(doc["options"].get("look_id"))
        scenes = []
        for scene in doc["scenes"]:
            shown = {**scene, "sent": compose(scene["prompt"], look)}
            if scene.get("image_id"):
                shown["url"] = f"/api/images/{scene['image_id']}"
                shown["thumb_url"] = f"/api/images/{scene['image_id']}/thumb"
            scenes.append(shown)
        film = None if doc.get("film") is None else {**doc["film"], "url": f"/api/stories/{doc['id']}/film"}
        return {**doc, "scenes": scenes, "film": film, "look": None if look is None else {"id": look["id"], "name": look["name"]}, "active": doc["status"] in ACTIVE}
