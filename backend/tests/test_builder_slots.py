"""The line for the Prompt builder's replies (`studio/builder/slots.py`, DESIGN.md §37.3 rule 9 and §58, criterion 664).

One reply is written at a time because Ollama has one GPU; the others wait. What these protect is that the waiting is FAIR and VISIBLE:
  - first come, first served: replies are written in the order their messages came, whatever chat they are in;
  - a waiting reply knows how many are ahead of it (those being written and those in front in the line), and that number goes down as they finish or leave;
  - leaving the line (Stop, or a closed page) costs nothing and never loses or leaks a slot: the next in line is served, and a slot that was never held is never given back;
  - `STUDIO_BUILDER_AT_ONCE` slots can be held at once;
  - the two other users of the gate (tag suggestions, describing a look) only wait their turn, with `async with slots.hold()`.
"""

from __future__ import annotations

import asyncio

import pytest

from studio.builder.slots import ReplySlots


def run(coroutine):
    return asyncio.run(coroutine)


async def settle() -> None:
    """Let every task that can run, run (a turn that can be served is served in the first of these)."""
    for _ in range(5):
        await asyncio.sleep(0)


def test_a_free_slot_is_taken_at_once_and_there_is_no_line():
    async def main():
        slots = ReplySlots(1)
        turn = slots.turn()
        await settle()
        assert turn.ready.done() and turn.holding and turn.ahead == 0
        assert (slots.writing, slots.waiting, slots.locked()) == (1, 0, True)
        turn.close()
        assert (slots.writing, slots.waiting, slots.locked()) == (0, 0, False)

    run(main())


def test_replies_are_served_in_the_order_they_were_asked_for_and_each_knows_how_many_are_ahead():
    async def main():
        slots = ReplySlots(1)
        turns = [slots.turn() for _ in range(4)]
        await settle()
        assert [t.ahead for t in turns] == [0, 1, 2, 3]  # the one being written counts, and so does each in front
        assert [t.ready.done() for t in turns] == [True, False, False, False]
        served = []
        for turn in turns:
            await asyncio.wait_for(turn.ready, 1)
            served.append(turns.index(turn))
            await settle()
            turn.close()
        assert served == [0, 1, 2, 3]

    run(main())


def test_the_numbers_go_down_as_the_replies_in_front_finish():
    async def main():
        slots = ReplySlots(1)
        a, b, c = slots.turn(), slots.turn(), slots.turn()
        await settle()
        assert (b.ahead, c.ahead) == (1, 2)
        a.close()
        await settle()
        assert b.ready.done() and (b.ahead, c.ahead) == (0, 1)  # b is being written now, c has one ahead of it
        b.close()
        await settle()
        assert c.ready.done() and c.ahead == 0

    run(main())


def test_a_reply_that_leaves_the_line_moves_the_others_up_and_is_never_served():
    async def main():
        slots = ReplySlots(1)
        a, b, c, d = slots.turn(), slots.turn(), slots.turn(), slots.turn()
        await settle()
        c.close()  # stopped while waiting, or its page was closed
        await settle()
        assert slots.waiting == 2 and (b.ahead, d.ahead) == (1, 2) and c.ready.cancelled()
        a.close()
        await settle()
        assert b.ready.done() and not d.ready.done()
        b.close()
        await settle()
        assert d.ready.done()  # c was never served, and nobody was kept waiting for it

    run(main())


def test_leaving_never_loses_or_invents_a_slot():
    async def main():
        slots = ReplySlots(1)
        holder = slots.turn()
        waiter = slots.turn()
        await settle()
        waiter.close()
        waiter.close()  # twice is harmless
        await settle()
        assert (slots.writing, slots.waiting) == (1, 0)  # the waiter never had a slot, so none was given back
        holder.close()
        holder.close()
        await settle()
        assert (slots.writing, slots.waiting, slots.locked()) == (0, 0, False)
        again = slots.turn()  # and the slot is there for the next
        await settle()
        assert again.ready.done() and slots.writing == 1
        again.close()

    run(main())


def test_as_many_replies_as_there_are_slots_are_written_at_once():
    async def main():
        slots = ReplySlots(2)
        a, b, c = slots.turn(), slots.turn(), slots.turn()
        await settle()
        assert a.ready.done() and b.ready.done() and not c.ready.done()
        assert (slots.writing, c.ahead) == (2, 2)  # both being written are ahead of it
        a.close()
        await settle()
        assert c.ready.done() and (slots.writing, slots.waiting) == (2, 0)

    run(main())


def test_hold_is_async_with_and_gives_the_slot_back_even_when_the_block_fails():
    async def main():
        slots = ReplySlots(1)
        async with slots.hold():
            assert slots.writing == 1 and slots.locked()
        assert slots.writing == 0
        with pytest.raises(RuntimeError):
            async with slots.hold():
                raise RuntimeError("the call to Ollama failed")
        assert slots.writing == 0 and not slots.locked()

    run(main())


def test_a_hold_waits_behind_a_reply_that_is_in_the_line_and_a_reply_behind_a_hold():
    async def main():
        slots = ReplySlots(1)
        order: list[str] = []

        async def holder(name: str):
            async with slots.hold():
                order.append(name)
                await asyncio.sleep(0.01)

        reply = slots.turn()  # a reply holds the slot first
        await settle()
        tasks = [asyncio.create_task(holder("tag suggestions")), asyncio.create_task(holder("describe a look"))]
        await settle()
        later = slots.turn()
        await settle()
        assert later.ahead == 3  # the reply being written and the two that asked before it
        reply.close()
        await asyncio.gather(*tasks)
        await asyncio.wait_for(later.ready, 1)
        assert order == ["tag suggestions", "describe a look"]
        later.close()

    run(main())


def test_a_hold_that_is_cancelled_while_it_waits_leaves_the_line_without_taking_a_slot():
    async def main():
        slots = ReplySlots(1)
        first = slots.turn()
        await settle()

        async def waiting():
            async with slots.hold():
                pytest.fail("it should never have been served")

        task = asyncio.create_task(waiting())
        await settle()
        assert slots.waiting == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert slots.waiting == 0 and slots.writing == 1
        first.close()
        assert slots.writing == 0

    run(main())
