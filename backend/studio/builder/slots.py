"""Who may write a reply now, and who is waiting in line (DESIGN.md §37.3 rule 9, §58).

Ollama has one GPU to share, so the studio lets `STUDIO_BUILDER_AT_ONCE` replies (1 unless said otherwise) be written at a time, and the others wait their turn. That was always so; what was
missing was any way to SEE the line: the waiting reply could say only "waiting", and could not say for how many others. This is the same gate, first come first served, that also knows its
line: a waiting reply is told how many replies are ahead of it (the ones being written and the ones in front of it), and is told again when that changes.

Three things use it, and all three only ever wait their turn: a chat's reply (`chat_routes`), a tag suggestion (`api.py`) and "describe a look from pictures" (`creative.py`). The last two
use `hold()`, which is `async with`; a reply uses `turn()`, because it has to look at its place in the line while it waits, and leave the line at once when it is stopped.
"""
from __future__ import annotations

import asyncio
from typing import Optional


class Turn:
    """One reply's place in the line, from the moment it is asked for. `ready` is done when the reply may be written; until then `ahead` says how many are in front of it."""

    def __init__(self, slots: "ReplySlots") -> None:
        self._slots = slots
        self.holding = False  # it has a slot: it is being written (or was)
        # asked for NOW, in this step and not on the next: that is what makes the line first come first served (the tasks start in the order they were made, and the gate serves its waiters in the
        # order they asked)
        slots._line.append(self)
        self.ready: "asyncio.Future[None]" = asyncio.ensure_future(slots._acquire(self))

    @property
    def ahead(self) -> int:
        """How many replies must be done before this one is: those being written now, and those in front of it in the line. 0 once it has its slot."""
        return self._slots._ahead(self)

    def close(self) -> None:
        """Leave: out of the line if still in it, or give the slot back if it has one. Safe to call twice, and from any state, so that it can sit in a `finally`."""
        if not self.ready.done():
            self.ready.cancel()  # (the cancelled wait takes this turn out of the line)
        self._slots._release(self)


class ReplySlots:
    """A gate of `size` slots, first come first served, with a visible line. Stands where an `asyncio.Semaphore(size)` stood: `locked()` is the same."""

    def __init__(self, size: int) -> None:
        self._free = asyncio.Semaphore(size)
        self._held = 0
        self._line: list[Turn] = []  # those that are waiting, in the order they will be served

    def locked(self) -> bool:
        """No slot is free: a reply asked for now would have to wait."""
        return self._free.locked()

    @property
    def writing(self) -> int:
        """How many replies hold a slot now."""
        return self._held

    @property
    def waiting(self) -> int:
        """How many are in the line."""
        return len(self._line)

    def turn(self) -> Turn:
        """Ask for a slot. Must be called from the event loop; the answer is `turn.ready`."""
        return Turn(self)

    def hold(self) -> "Hold":
        """`async with slots.hold():` waits for a slot and gives it back at the end of the block."""
        return Hold(self)

    # -------------------------------------------------------------------------------------------------------------- inside
    async def _acquire(self, turn: Turn) -> None:
        try:
            await self._free.acquire()
        except asyncio.CancelledError:
            self._leave(turn)
            raise
        self._leave(turn)
        self._held += 1
        turn.holding = True

    def _leave(self, turn: Turn) -> None:
        try:
            self._line.remove(turn)
        except ValueError:
            pass

    def _release(self, turn: Turn) -> None:
        self._leave(turn)
        if turn.holding:
            turn.holding = False
            self._held -= 1
            self._free.release()

    def _ahead(self, turn: Turn) -> int:
        try:
            return self._held + self._line.index(turn)
        except ValueError:
            return 0


class Hold:
    """`async with slots.hold():` (see `ReplySlots.hold`)."""

    def __init__(self, slots: ReplySlots) -> None:
        self._slots = slots
        self._turn: Optional[Turn] = None

    async def __aenter__(self) -> "Hold":
        self._turn = self._slots.turn()
        try:
            await self._turn.ready
        except BaseException:
            self._turn.close()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._turn is not None:
            self._turn.close()
