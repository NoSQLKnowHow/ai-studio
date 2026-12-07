"""The Creative director (DESIGN.md §54): say what you want, and the studio makes several different pictures of it, looks at them, learns from what it sees, tries again, and shows you the best few.

One session is one goal. What happens, in order:

  1. **Plan.** The Prompt builder's language model reads the goal and writes a few *directions*: different ways to picture it (a title and a full prompt each), not the same picture four times.
  2. **Make.** One ordinary picture run per direction, in the ordinary queue: they appear in the history and can be cancelled, kept, reused and compared like any other.
  3. **Judge.** The vision model looks at each finished picture beside the goal and the words that made it, and says in plain words what works, what does not, and how to say it better, with a
     score from 1 to 10. (Without a vision model the pictures are not judged, and the session says so and stops after the first round: it does not pretend.)
  4. **Refine.** The best half of the directions go round again with the words the judge suggested; then judge again. Up to three rounds.
  5. **The best few.** The pictures of every round, ranked by score (a later round first on a tie), the top few shown with what the judge said of each; Keep them in one press.

What this is not: it does not decide for you. Every picture it makes stays in the history, the scores are a language model's opinion of a picture (and say so on the page), and **nothing is kept or
deleted without a press**. It never sends a picture anywhere but to the Ollama server the Prompt builder already uses.

The session is a document (`docstore.py`) that the service advances **one step at a time**, each step saved before the next: a restart of the studio finds the session where it was and carries on
(a run that was queued is still queued; one that was made is judged). Every step is safe to repeat. `DirectorService.tick` is what the background loop calls; a test calls it by hand.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import math
import secrets
from typing import Any, Optional, Protocol, Sequence

from .builder.ollama import OllamaError
from .docstore import DocStore, valid_id
from .looks import LookStore, compose, now

log = logging.getLogger("studio.director")

DIRECTIONS_MIN, DIRECTIONS_MAX, DIRECTIONS_DEFAULT = 2, 4, 3
ROUNDS_MIN, ROUNDS_MAX, ROUNDS_DEFAULT = 1, 3, 2
KEEP_MIN, KEEP_MAX, KEEP_DEFAULT = 1, 4, 3
GOAL_MAX = 2000
TITLE_MAX = 60
PROMPT_MAX = 900
NOTE_MAX = 400
SESSIONS_MAX = 60  # a runaway limit, as for looks
JUDGE_SIDE = 1024  # the longest side of the picture the judge is shown (a smaller picture is judged as quickly and sent as lightly)
TICK_SECONDS = 1.0
RETRIES = 2  # a call to the language model is tried this many times before the step is given up

ACTIVE = frozenset({"planning", "making", "judging"})
FINISHED = frozenset({"done", "failed", "canceled"})
RUN_DONE = frozenset({"done"})
RUN_ENDED = frozenset({"done", "failed", "canceled"})


class DirectorRefused(Exception):
    """A session that cannot be started or changed. `status` and `code` are the response's."""

    def __init__(self, status: int, code: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.status, self.code, self.message, self.hint = status, code, message, hint


# ------------------------------------------------------------------------------------------------------------------------------------- what is asked of the model
PLAN_INSTRUCTIONS = (
    "You are a creative director. A person tells you what they want a picture of. You propose different directions, each a different way to picture it: a different viewpoint, light, "
    "composition, mood or style, not small variations of one picture. For each direction write a `title` (up to six words) and a `prompt`: a complete description of the picture to make, in "
    "plain concrete sentences about what is seen (subject, setting, light, colour, composition, style). Do not start with 'a picture of' or 'an image of'. Never put text, names of artists or "
    "brands in the prompt. Add a `negative` only if something clearly should not appear (otherwise an empty string). Answer with JSON only."
)
JUDGE_INSTRUCTIONS = (
    "You are a picture editor. You are shown one picture, the goal the person has, and the words that were used to make the picture. Judge how well the picture meets the goal. Give `score`: a "
    "whole number from 1 (does not meet it) to 10 (exactly what was wanted). Be honest and use the whole range. Give `strengths`: one or two sentences on what works. Give `problems`: one or "
    "two sentences on what does not (an empty string if nothing). Give `next_prompt`: the words rewritten to keep what works and fix what does not, as a complete description of the picture, in "
    "plain concrete sentences, no more than 700 characters. Answer with JSON only."
)


def plan_schema(count: int) -> dict[str, Any]:
    entry = {"type": "object", "properties": {"title": {"type": "string"}, "prompt": {"type": "string"}, "negative": {"type": "string"}}, "required": ["title", "prompt"]}
    return {"type": "object", "properties": {"directions": {"type": "array", "items": entry, "maxItems": count}}, "required": ["directions"]}


JUDGE_SCHEMA = {"type": "object", "properties": {"score": {"type": "integer"}, "strengths": {"type": "string"}, "problems": {"type": "string"}, "next_prompt": {"type": "string"}},
                "required": ["score", "strengths", "problems", "next_prompt"]}


def plan_messages(goal: str, count: int, look: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """The conversation that asks for `count` directions. A look is told to the model so that the directions do not fight it (its words are added to every prompt by the studio, not by the model)."""
    lines = [f"What the person wants: {goal.strip()}", f"Write {count} different directions."]
    if look is not None:
        lines.insert(1, "Every picture will also be made in this look, which the studio adds to each prompt, so do not repeat it and do not contradict it: "
                        + " ".join(piece for piece in (str(look.get("character", "")).strip(), str(look.get("style", "")).strip()) if piece))
    return [{"role": "system", "content": PLAN_INSTRUCTIONS}, {"role": "user", "content": "\n".join(lines)}]


def judge_messages(goal: str, prompt: str, image_b64: str, round_number: int) -> list[dict[str, Any]]:
    lines = [f"The goal: {goal.strip()}", f"The words used to make this picture (round {round_number}): {prompt.strip()}", "Judge the picture."]
    return [{"role": "system", "content": JUDGE_INSTRUCTIONS}, {"role": "user", "content": "\n".join(lines), "images": [image_b64]}]


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def read_plan(text: str, count: int) -> list[dict[str, str]]:
    """The directions in the model's answer: each a title, a prompt and a negative, cleaned and cut; the ones without words and the ones that repeat another's prompt are dropped; at most `count`.
    An answer that is not the asked shape, or that has no direction left, raises `OllamaError('bad_answer')`."""
    try:
        raw = json.loads(text)["directions"]
        if not isinstance(raw, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise OllamaError("bad_answer", "The model's answer could not be read as directions.", "Try again.") from None
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        prompt = _clean(item.get("prompt"), PROMPT_MAX)
        if not prompt or prompt.lower() in seen:
            continue
        seen.add(prompt.lower())
        found.append({"title": _clean(item.get("title"), TITLE_MAX) or f"Direction {len(found) + 1}", "prompt": prompt, "negative": _clean(item.get("negative"), PROMPT_MAX)})
    if not found:
        raise OllamaError("bad_answer", "The model did not write any direction.", "Try again, or say more about what you want.")
    return found[:count]


def read_judgement(text: str) -> dict[str, Any]:
    """The judge's answer: a score clamped to 1 to 10, what works, what does not, and the words for the next try (cut to the limits). A score that is not a number, or an answer that is not the asked
    shape, raises `OllamaError('bad_answer')`."""
    try:
        data = json.loads(text)
        score = data["score"]
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise OllamaError("bad_answer", "The model's answer could not be read as a judgement.", "Try again.") from None
    return {"score": max(1, min(10, int(round(score)))), "strengths": _clean(data.get("strengths"), NOTE_MAX), "problems": _clean(data.get("problems"), NOTE_MAX),
            "next_prompt": _clean(data.get("next_prompt"), PROMPT_MAX)}


def shrink(image_bytes: bytes) -> str:
    """The picture as the judge is shown it: at most JUDGE_SIDE on its long side, flattened onto white if it has transparency, as a JPEG, in base64."""
    from PIL import Image

    with Image.open(io.BytesIO(image_bytes)) as source:
        picture = source.convert("RGBA")
    flat = Image.new("RGB", picture.size, (255, 255, 255))
    flat.paste(picture, mask=picture.getchannel("A"))
    flat.thumbnail((JUDGE_SIDE, JUDGE_SIDE))
    out = io.BytesIO()
    flat.save(out, format="JPEG", quality=85)
    return base64.b64encode(out.getvalue()).decode("ascii")


# ------------------------------------------------------------------------------------------------------------------------------------- choosing
def rank(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The judged entries, best first: by score, a later round before an earlier one on a tie (it was made with what the judge had said), then in the order they were made. Entries that
    were not judged, or whose picture was not made, are not ranked."""
    judged = [entry for entry in entries if entry.get("score") is not None and entry.get("image_id")]
    return sorted(judged, key=lambda entry: (-entry["score"], -entry["round"], entry["order"]))


def winners(entries: Sequence[dict[str, Any]], round_number: int, directions: int) -> list[dict[str, Any]]:
    """The entries of a round that go on to the next: the best half of the directions (rounded up, at least one) of those that were judged."""
    mine = [entry for entry in entries if entry["round"] == round_number]
    return rank(mine)[:max(1, math.ceil(directions / 2))]


def session_summary(doc: dict[str, Any]) -> str:
    made = [entry for entry in doc["entries"] if entry.get("image_id")]
    rounds = max((entry["round"] for entry in doc["entries"]), default=0)
    judged = bool(rank(doc["entries"]))
    best = len(doc.get("best", []))
    return (f"Made {len(made)} picture{'s' if len(made) != 1 else ''} in {rounds} round{'s' if rounds != 1 else ''}"
            + (f"; the best {best} {'is' if best == 1 else 'are'} shown first." if judged else "; they were not judged (no vision model)."))


# ------------------------------------------------------------------------------------------------------------------------------------- what the service needs of the rest of the studio
class RunPort(Protocol):
    """The runs a session makes, as the service sees them (the studio's real one is `JobRunPort`, a test's is a script)."""

    async def make(self, prompt: str, negative: str, image_model: str, aspect: str, seed: int) -> str:
        """Queue one picture and return its run id. Raises `QueueFull` (try again later) or `DirectorRefused` (never going to work)."""

    def status(self, run_id: str) -> dict[str, Any]:
        """`{"status": queued|running|done|failed|canceled, "image_id": str|None, "error": str|None}`; a run that is gone is `canceled`."""

    def picture(self, image_id: str) -> Optional[bytes]:
        """The picture's file, or None."""

    async def cancel(self, run_id: str) -> None: ...

    async def keep(self, run_id: str) -> None: ...


class QueueFull(Exception):
    """The queue has no room: the step is tried again at the next tick."""


class DirectorService:
    def __init__(self, store: DocStore, builder: Any, runs: RunPort, looks: LookStore, *, image_models: Any = None):
        self.store, self.builder, self.runs, self.looks = store, builder, runs, looks
        self._image_models = image_models  # `Registry` or None: to check a model's name and its shapes
        self._lock = asyncio.Lock()  # one step at a time: the loop and a press never advance one session together

    # ---------------------------------------------------------------------------------------------------------------- starting and asking
    def available(self, *, ask: bool = True) -> dict[str, Any]:
        """`capabilities.director`: whether it can work here (it needs the Prompt builder's model), and whether it can judge (a vision model). With `ask` False (the capabilities, which are
        read all the time and must never wait for Ollama) the answer to "can it judge" is what was last found out, or None (not known yet); with `ask` it is looked up now (blocking)."""
        ready = bool(self.builder.fake or self.builder.configured)
        if not ready:
            return {"available": False, "reason": "The Creative director needs the Prompt builder's Ollama. Set STUDIO_OLLAMA_URL.", "judges": False, "judge_note": None}
        see = bool(self.builder.probe().vision) if ask else self.builder.cached().get("vision")
        return {"available": True, "reason": None, "judges": see,
                "judge_note": None if see is not False else "Ollama's model cannot look at pictures, so the pictures will be made but not judged. Set STUDIO_OLLAMA_VISION_MODEL to a model that can."}

    def check(self, body: Any) -> dict[str, Any]:
        """The options of a new session, checked: the goal, the number of directions, rounds and the pictures kept, the model, the shape and the look. Raises DirectorRefused."""
        if not isinstance(body, dict):
            raise DirectorRefused(422, "bad_request", "A session needs a goal.")
        goal = " ".join(str(body.get("goal", "")).split())
        if not goal:
            raise DirectorRefused(422, "no_goal", "Say what you want a picture of.")
        if len(goal) > GOAL_MAX:
            raise DirectorRefused(422, "goal_too_long", f"The goal is {len(goal)} characters; the limit is {GOAL_MAX}.")
        numbers = {}
        for key, low, high, default in (("directions", DIRECTIONS_MIN, DIRECTIONS_MAX, DIRECTIONS_DEFAULT), ("rounds", ROUNDS_MIN, ROUNDS_MAX, ROUNDS_DEFAULT), ("keep", KEEP_MIN, KEEP_MAX, KEEP_DEFAULT)):
            value = body.get(key, default)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise DirectorRefused(422, f"bad_{key}", f"{key.capitalize()} must be a whole number from {low} to {high}.")
            numbers[key] = value
        image_model = body.get("image_model") or ""
        aspect = body.get("aspect") or "16:9"
        if self._image_models is not None:
            try:
                model = self._image_models.info(image_model)
            except Exception as exc:  # the registry's own words (UnknownImageModel)
                raise DirectorRefused(422, "unknown_model", str(exc)) from exc
            if aspect not in model.aspect_ratios:
                raise DirectorRefused(422, "bad_aspect", f"{model.name} has no shape {aspect!r}; it has: {', '.join(model.aspect_ratios)}.")
            if model.is_default:
                image_model = ""
        look_id = body.get("look_id") or None
        if look_id is not None and (not valid_id(look_id) or self.looks.get(look_id) is None):
            raise DirectorRefused(422, "unknown_look", "That look is not there any more.")
        return {"goal": goal, **numbers, "image_model": image_model, "aspect": aspect, "look_id": look_id}

    def create(self, body: Any) -> dict[str, Any]:
        """Start a session: checked, saved as planning, and the loop takes it from there. Raises DirectorRefused."""
        status = self.available()
        if not status["available"]:
            raise DirectorRefused(409, "director_unavailable", status["reason"] or "The Creative director cannot work here.")
        options = self.check(body)
        if len(self.store.all()) >= SESSIONS_MAX:
            raise DirectorRefused(409, "too_many_sessions", f"You have {SESSIONS_MAX} sessions, which is as many as the studio keeps. Delete one first.")
        doc_id = self.store.new_id()
        doc = {"id": doc_id, "created_at": now(), "updated_at": now(), "kind": "director", "goal": options["goal"], "options": {k: v for k, v in options.items() if k != "goal"},
               "status": "planning", "message": "Writing the directions…", "error": None, "round": 0, "entries": [], "best": [], "retries": 0, "judges": status["judges"], "seed": secrets.randbelow(2**31)}
        self.store.put(doc_id, doc)
        return doc

    def delete(self, doc_id: str) -> bool:
        return self.store.delete(doc_id)

    async def cancel(self, doc_id: str) -> Optional[dict[str, Any]]:
        """Stop a session: the pictures that are still waiting are cancelled, the ones that are made stay. Returns the session, or None when it is not there."""
        async with self._lock:
            doc = self.store.get(doc_id)
            if doc is None:
                return None
            if doc["status"] in FINISHED:
                return doc
            for entry in doc["entries"]:
                if entry.get("run_id") and entry["state"] in ("making", "waiting"):
                    await self.runs.cancel(entry["run_id"])
            doc.update(status="canceled", message="Stopped. The pictures that were made are in the history.", updated_at=now())
            self.store.put(doc_id, doc)
            return doc

    async def keep_best(self, doc_id: str) -> Optional[list[str]]:
        """Keep (pin) the runs of the best pictures: the one press that does it. Returns the run ids kept, or None when the session is not there."""
        doc = self.store.get(doc_id)
        if doc is None:
            return None
        by_id = {entry["id"]: entry for entry in doc["entries"]}
        kept = [by_id[entry_id]["run_id"] for entry_id in doc.get("best", []) if entry_id in by_id and by_id[entry_id].get("run_id")]
        for run_id in kept:
            await self.runs.keep(run_id)
        return kept

    # ---------------------------------------------------------------------------------------------------------------- the loop
    async def tick(self) -> int:
        """Advance every session that is not finished by one step. Returns how many were advanced."""
        advanced = 0
        for doc in self.store.all():
            if doc.get("kind") == "director" and doc["status"] in ACTIVE:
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
            except Exception:  # noqa: BLE001  (a session that goes wrong must not stop the others, or the studio)
                log.exception("the Creative director's step failed")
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
            elif doc["status"] == "judging":
                await self._judge(doc)
        except OllamaError as exc:
            doc["retries"] = doc.get("retries", 0) + 1
            if doc["retries"] >= RETRIES:
                self._give_up(doc, exc)
            else:
                doc["message"] = f"The model did not answer well ({exc.message}). Trying again…"
            self._save(doc)

    # ---------------------------------------------------------------------------------------------------------------- one step each
    async def _plan(self, doc: dict[str, Any]) -> None:
        options = doc["options"]
        look = self.looks.get(options.get("look_id"))
        messages = plan_messages(doc["goal"], options["directions"], look)
        text = await asyncio.to_thread(self._ask, False, messages, plan_schema(options["directions"]))
        plan = read_plan(text, options["directions"])
        doc["entries"] = [self._entry(1, number, item["title"], item["prompt"], item["negative"], None) for number, item in enumerate(plan, 1)]
        doc.update(round=1, status="making", message=f"Making {len(plan)} directions…", retries=0)
        self._save(doc)

    @staticmethod
    def _entry(round_number: int, number: int, title: str, prompt: str, negative: str, parent: Optional[str]) -> dict[str, Any]:
        return {"id": f"r{round_number}d{number}", "round": round_number, "order": number, "title": title, "prompt": prompt, "negative": negative, "parent": parent, "state": "waiting",
                "run_id": None, "image_id": None, "error": None, "score": None, "strengths": "", "problems": "", "next_prompt": ""}

    async def _make(self, doc: dict[str, Any]) -> None:
        options = doc["options"]
        look = self.looks.get(options.get("look_id"))
        mine = [entry for entry in doc["entries"] if entry["round"] == doc["round"]]
        for entry in mine:
            if entry["state"] == "waiting":
                try:
                    entry["run_id"] = await self.runs.make(compose(entry["prompt"], look), entry["negative"], options["image_model"], options["aspect"], doc["seed"] + entry["order"] + 100 * entry["round"])
                    entry["state"] = "making"
                except QueueFull:
                    break  # the rest wait for room: tried again at the next tick
                except DirectorRefused as exc:
                    entry.update(state="failed", error=exc.message)
        for entry in mine:
            if entry["state"] == "making":
                seen = self.runs.status(entry["run_id"])
                if seen["status"] == "done" and seen.get("image_id"):
                    entry.update(state="made", image_id=seen["image_id"])
                elif seen["status"] in RUN_ENDED:
                    entry.update(state="failed", error=seen.get("error") or ("Cancelled." if seen["status"] == "canceled" else "The picture could not be made."))
        if any(entry["state"] in ("waiting", "making") for entry in mine):
            self._save(doc)
            return
        made = [entry for entry in mine if entry["state"] == "made"]
        if not made:
            reason = next((entry["error"] for entry in mine if entry["error"]), "No picture could be made.")
            doc.update(status="failed", message="No picture could be made.", error={"message": reason, "hint": "See the history for the runs that failed."})
        elif not doc.get("judges"):  # nothing to judge with: say so, and stop after the first round rather than refine blind
            self._finish(doc, judged=False)
        else:
            doc.update(status="judging", message=f"Looking at {len(made)} picture{'s' if len(made) != 1 else ''}…", retries=0)
        self._save(doc)

    async def _judge(self, doc: dict[str, Any]) -> None:
        todo = [entry for entry in doc["entries"] if entry["round"] == doc["round"] and entry["state"] == "made"]
        if todo:
            entry = todo[0]
            data = await asyncio.to_thread(self.runs.picture, entry["image_id"])
            if data is None:
                entry.update(state="judged", problems="The picture could not be read to be judged.")
            else:
                text = await asyncio.to_thread(self._ask, True, judge_messages(doc["goal"], entry["prompt"], await asyncio.to_thread(shrink, data), doc["round"]), JUDGE_SCHEMA)
                entry.update(read_judgement(text), state="judged")
            doc.update(retries=0, message=f"Judged {sum(1 for e in doc['entries'] if e['round'] == doc['round'] and e['state'] == 'judged')} of "
                                           f"{sum(1 for e in doc['entries'] if e['round'] == doc['round'] and e['state'] in ('made', 'judged'))}…")
            self._save(doc)
            return
        options = doc["options"]
        if doc["round"] >= options["rounds"]:
            self._finish(doc, judged=True)
        else:
            goers = winners(doc["entries"], doc["round"], options["directions"])
            if not goers:  # nothing could be judged: there is nothing to learn from, so stop here
                self._finish(doc, judged=bool(rank(doc["entries"])))
            else:
                number = doc["round"] + 1
                doc["entries"] += [self._entry(number, order, f"{won['title']} (round {number})", won["next_prompt"] or won["prompt"], won["negative"], won["id"])
                                   for order, won in enumerate(goers, 1)]
                doc.update(round=number, status="making", message=f"Round {number}: making {len(goers)} refined picture{'s' if len(goers) != 1 else ''}…", retries=0)
        self._save(doc)

    def _finish(self, doc: dict[str, Any], *, judged: bool) -> None:
        ranked = rank(doc["entries"]) if judged else []
        doc["best"] = [entry["id"] for entry in ranked[:doc["options"]["keep"]]]
        doc.update(status="done", message=session_summary(doc), retries=0)

    def _give_up(self, doc: dict[str, Any], exc: OllamaError) -> None:
        """The model could not be got to answer: a session that has pictures keeps them, and one that has none has failed."""
        if doc["status"] == "judging":  # the pictures are made: show them, ranked as far as they were judged
            for entry in doc["entries"]:
                if entry["state"] == "made":
                    entry.update(state="judged", problems=f"Not judged: {exc.message}")
            self._finish(doc, judged=bool(rank(doc["entries"])))
            doc["message"] = f"The judge stopped answering ({exc.message}). " + doc["message"]
        else:
            doc.update(status="failed", message="The director could not start.", error={"message": exc.message, "hint": exc.hint})

    def _ask(self, vision: bool, messages: list[dict[str, Any]], schema: dict[str, Any]) -> str:
        """One call to the model (blocking: the caller runs it in a thread): words only for the plan, the vision model for the judge, thinking off so that a step takes seconds."""
        model = self.builder.model_for(vision)
        call = self.builder.chat(model, messages, think=False, schema=schema)
        return "".join(piece.text for piece in call if piece.kind == "content")

    # ---------------------------------------------------------------------------------------------------------------- what the page is shown
    def view(self, doc: dict[str, Any]) -> dict[str, Any]:
        """The session as the page reads it: the document, with each picture's address and a note on how it was judged. The prompt the studio sent (with the look) is the entry's own plus the look."""
        look = self.looks.get(doc["options"].get("look_id"))
        entries = []
        for entry in doc["entries"]:
            shown = {**entry}
            if entry.get("image_id"):
                shown["url"] = f"/api/images/{entry['image_id']}"
                shown["thumb_url"] = f"/api/images/{entry['image_id']}/thumb"
            shown["sent"] = compose(entry["prompt"], look)
            entries.append(shown)
        return {**doc, "entries": entries, "look": None if look is None else {"id": look["id"], "name": look["name"]}, "active": doc["status"] in ACTIVE}
