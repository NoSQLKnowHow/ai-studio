"""Looks: a saved way for pictures to look, used again and again (DESIGN.md §53, the Consistency studio).

A look is what makes several pictures belong together: a **style** (how it is made: the light, the colour, the material, the mood) and a **character** (who or what recurs: the woman with the red
coat, the lighthouse keeper, the small grey cat), each a few sentences, and up to four **pictures** that show it (to look at, to describe from, and, in Edit, to put in the tray). Nothing about a
look is magic: choosing one **adds its words to the prompt** (the same way for the Images tab, the Creative director and Story to screen, so that three features that need the same thing do it the
same way), and the run records which look it was made with.

The words are added by `compose` and by nothing else; the page has a copy of the same rule (`looks.ts`) and both are tested on the same cases (`tests/looks_contract.json`), as the music
descriptions are (§51.2), so that what the page shows as "what will be sent" is what the server sends.

Describing a look from pictures asks the Prompt builder's vision model (§37.1) for the style and the character in plain words; nothing is stored by that: the person reads what it wrote, edits it
and saves. Looks live in `<data>/looks/` (one JSON file each, `docstore.py`).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from .builder.ollama import OllamaError
from .builder.service import BuilderService
from .docstore import DocStore, valid_id

NAME_MAX = 60
TEXT_MAX = 600  # characters of a look's style, and of its character
PICTURES_MAX = 4
LOOKS_MAX = 100  # how many a person may keep (a folder of a few kilobytes each: a limit on mistakes, not on use)
ENDERS = ".!?…"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ------------------------------------------------------------------------------------------------------------------------------------- the words
def _sentence(text: str) -> str:
    """One piece of a look, as a sentence: white space made single, the first letter a capital, and a full stop added when it does not end in one. Empty stays empty."""
    text = " ".join(text.split())
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text[-1] in ENDERS else text + "."


def compose(prompt: str, look: Optional[dict[str, Any]]) -> str:
    """The prompt with a look's words after it: the prompt as the person wrote it, then the look's character, then its style, each a sentence, joined by one space. A look with neither is the
    prompt unchanged, and so is no look. The prompt itself is not touched (its own full stop, or none, stays), so that a person who reads what was sent recognises their words."""
    if look is None:
        return prompt
    added = [piece for piece in (_sentence(str(look.get("character", ""))), _sentence(str(look.get("style", "")))) if piece]
    if not added:
        return prompt
    base = prompt.strip()
    return " ".join([base + ("" if not base or base[-1] in ENDERS else "."), *added]) if base else " ".join(added)


# ------------------------------------------------------------------------------------------------------------------------------------- checking a look
def check_look(data: Any) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """A look from what a request said: (the clean look's own fields, the problems as (field, words)). The clean look has `name`, `style`, `character` and `pictures`."""
    problems: list[tuple[str, str]] = []
    if not isinstance(data, dict):
        return {}, [("body", "A look is an object with a name, a style, a character and pictures.")]
    name = " ".join(str(data.get("name", "")).split())
    if not name:
        problems.append(("name", "Give the look a name."))
    elif len(name) > NAME_MAX:
        problems.append(("name", f"The name is {len(name)} characters; the limit is {NAME_MAX}."))
    texts: dict[str, str] = {}
    for key in ("style", "character"):
        value = data.get(key, "")
        if not isinstance(value, str):
            problems.append((key, f"The {key} must be text."))
            value = ""
        value = value.strip()
        if len(value) > TEXT_MAX:
            problems.append((key, f"The {key} is {len(value)} characters; the limit is {TEXT_MAX}."))
        texts[key] = value
    if not texts["style"] and not texts["character"] and not problems:
        problems.append(("style", "A look needs a style or a character (or both): nothing would be added to a prompt."))
    pictures = data.get("pictures", [])
    if not isinstance(pictures, list) or not all(valid_id(item) for item in pictures):
        problems.append(("pictures", "The pictures must be a list of picture ids."))
        pictures = []
    elif len(pictures) > PICTURES_MAX:
        problems.append(("pictures", f"A look has at most {PICTURES_MAX} pictures; this one has {len(pictures)}."))
    pictures = list(dict.fromkeys(pictures))  # (once each, in order)
    return {"name": name, "style": texts["style"], "character": texts["character"], "pictures": pictures}, problems


class LookStore:
    """The looks, as documents (`docstore.DocStore`)."""

    def __init__(self, store: DocStore):
        self.store = store

    def all(self) -> list[dict[str, Any]]:
        return self.store.all()

    def get(self, look_id: Optional[str]) -> Optional[dict[str, Any]]:
        return self.store.get(look_id) if look_id else None

    def create(self, clean: dict[str, Any]) -> dict[str, Any]:
        """Make a look from `check_look`'s clean fields. Raises LookRefused when there are as many as are allowed."""
        if len(self.store.all()) >= LOOKS_MAX:
            raise LookRefused(409, "too_many_looks", f"You have {LOOKS_MAX} looks, which is as many as the studio keeps. Delete one first.")
        look_id = self.store.new_id()
        made = {"id": look_id, "created_at": now(), "updated_at": now(), **clean}
        self.store.put(look_id, made)
        return made

    def update(self, look_id: str, clean: dict[str, Any]) -> Optional[dict[str, Any]]:
        current = self.get(look_id)
        if current is None:
            return None
        changed = {**current, **clean, "id": look_id, "created_at": current.get("created_at", now()), "updated_at": now()}
        self.store.put(look_id, changed)
        return changed

    def delete(self, look_id: str) -> bool:
        return self.store.delete(look_id)


class LookRefused(Exception):
    """A look that cannot be made or used. `status` and `code` are the response's."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ------------------------------------------------------------------------------------------------------------------------------------- describing from pictures
DESCRIBE_INSTRUCTIONS = (
    "You look at pictures that belong together and write down what makes them look like one set, so that another artist could make new pictures in the same look. "
    "Write two things. `style`: how the pictures are made, in plain words: the medium, the light, the colours, the texture, the mood; nothing about what is in them. "
    "`character`: who or what appears again and again (a person, a creature, an object), described so that it can be drawn the same way each time: age, build, hair, clothes, markings, colours; "
    "an empty string when nothing recurs. Plain sentences, no names of artists or brands, no more than 400 characters each. Answer with JSON only."
)
DESCRIBE_SCHEMA = {"type": "object", "properties": {"style": {"type": "string"}, "character": {"type": "string"}}, "required": ["style", "character"]}


def describe_messages(images: Sequence[str]) -> list[dict[str, Any]]:
    """The conversation: the instructions, then one message with the pictures (base64) and what is asked."""
    count = len(images)
    ask = f"Describe the look of {'this picture' if count == 1 else f'these {count} pictures'}."
    return [{"role": "system", "content": DESCRIBE_INSTRUCTIONS}, {"role": "user", "content": ask, "images": list(images)}]


def read_description(text: str) -> dict[str, str]:
    """The style and the character in the model's answer, cleaned and cut to the limits. An answer that is not the asked shape raises `OllamaError('bad_answer')`."""
    try:
        data = json.loads(text)
        style, character = data["style"], data["character"]
        if not isinstance(style, str) or not isinstance(character, str):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise OllamaError("bad_answer", "The model's answer could not be read as a look.", "Try again.") from None
    return {"style": " ".join(style.split())[:TEXT_MAX], "character": " ".join(character.split())[:TEXT_MAX]}


def describe(service: BuilderService, images: Sequence[str]) -> dict[str, str]:
    """Ask the vision model for the style and the character of these pictures. Blocking (the route runs it in a thread). Raises OllamaError."""
    messages = describe_messages(images)
    model = service.model_for(True)
    call = service.chat(model, messages, think=False, schema=DESCRIBE_SCHEMA)
    return read_description("".join(piece.text for piece in call if piece.kind == "content"))
