"""A folder of small JSON documents, one file each (DESIGN.md §53 to §56): where the studio keeps its looks, its director sessions and its stories.

Why files and not the database: these are a person's own small documents, a few hundred bytes to a few kilobytes each, that are read whole and written whole; they change the shape of the
database for nothing (no schema change, so a studio that is rolled back to an older release still opens its database, §13), and a person can read, copy or delete one with a file manager. The
price is that there is no query: `all()` reads the folder, which is fine for the tens of documents a person has.

What this protects:
  - **a write is all or nothing**: the document is written to `<id>.json.part` and moved into place, so a power cut or a crash leaves the old document or the new one, never half of one;
  - **an id is a name the studio made** (32 hex digits), checked on every read, write and delete, so that an id that came from a request can never name a file outside the folder;
  - **a file that is not a document is skipped**, not fatal: one damaged file does not take the list down (it is logged, and left where it is for the person to look at);
  - **two threads cannot interleave**: one lock per store, because the background services and the requests both write.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("studio.docstore")

_ID = re.compile(r"^[0-9a-f]{32}$")


def valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID.match(value) is not None


class DocStore:
    """The documents of one kind, in `<data>/<name>/`."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.RLock()

    def new_id(self) -> str:
        return secrets.token_hex(16)

    def path(self, doc_id: str) -> Path:
        if not valid_id(doc_id):
            raise ValueError(f"{doc_id!r} is not a document id.")
        return self.root / f"{doc_id}.json"

    def put(self, doc_id: str, doc: dict[str, Any]) -> None:
        """Write the whole document, atomically."""
        path = self.path(doc_id)
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".part")
            try:
                partial.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(partial, path)
            finally:
                partial.unlink(missing_ok=True)

    def get(self, doc_id: str) -> Optional[dict[str, Any]]:
        """The document, or None when it is not there, is not a valid id, or is not a JSON object."""
        if not valid_id(doc_id):
            return None
        path = self.path(doc_id)
        with self._lock:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            except (OSError, ValueError) as exc:
                log.warning("the document %s could not be read (%s); it is left where it is", path.name, exc)
                return None
        return data if isinstance(data, dict) else None

    def delete(self, doc_id: str) -> bool:
        """True if a document was removed."""
        if not valid_id(doc_id):
            return False
        path = self.path(doc_id)
        with self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                return False
        return True

    def all(self) -> list[dict[str, Any]]:
        """Every document, newest first by its `created_at` (then by id, so that the order never depends on the disk)."""
        found: list[dict[str, Any]] = []
        with self._lock:
            if not self.root.is_dir():
                return []
            for path in sorted(self.root.glob("*.json")):
                if not valid_id(path.stem):
                    continue
                doc = self.get(path.stem)
                if doc is not None:
                    found.append(doc)
        return sorted(found, key=lambda doc: (str(doc.get("created_at", "")), str(doc.get("id", ""))), reverse=True)
