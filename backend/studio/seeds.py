"""The seeds of a run's pictures (DESIGN.md section 57).

A run has ONE seed that the person sees and can type, its *base seed*, and several pictures when it asks for several. Each picture needs a seed of its own, or all of them would
be the same picture. Until 1.32 the rule was the plainest one: `base`, `base + 1`, `base + 2`, ... A run of four pictures at seed 123 had the seeds 123, 124, 125 and 126.

That was a poor rule to look at and a poor one to live with:

* it *looks* like four neighbours (and the card said "seeds 123-126"), where the pictures are four unrelated draws;
* two runs a person makes with seeds that are only a step apart SHARE pictures: seed 123 with four pictures and seed 124 with four pictures have three seeds in common, so three of
  the pictures of the second run are copies of the first run's, which is the opposite of what asking for a new seed is for.

The rule now (`spread_seeds`): **the first picture keeps the base seed** (so one picture at seed 123 is, as it always was, seed 123, and what a person types is what the first picture
uses), and **every other picture takes a seed that is far from all the others**, by a fixed mixing of the base seed and the picture's place. The mixing is an avalanche function
(a change of one bit anywhere in its input changes about half the bits of its output), so base seeds that are one apart give batches that have nothing in common, and no two seeds of a
batch are ever less than `MIN_GAP` apart (about 0.1 % of the whole range of seeds).

It is a pure function of the base seed and the place: the same words, settings and base seed still make the same pictures, which is what Reuse, Retry and Regenerate larger rely on.
**Because of that, the rule is part of every recorded run's recipe and must never change under it:** a run made with this rule records `seed_spread: true`, a run made before the rule
existed has no such record and keeps `sequential_seeds`, and `tests/test_seeds.py` pins exact values so that a change of the mixing cannot go unnoticed.

The Images tab (Generate and Edit) got it first, on request; the Music tab's versions and the Vector tab's drawings followed, on request, with the same rule and the same record. A Video run
has one seed and is not concerned. `sequential_seeds` is what a run made before the rule was made with, and is still what it is repeated with.
"""
from __future__ import annotations

from . import presets as P

_MASK = 0xFFFFFFFF  # a seed is 32 bits (`P.SEED_MAX` is 2**32 - 1)

# No two seeds of one batch are nearer than this: 2**22, about a thousandth of the whole range. With the most pictures a run may be asked for (64) the seeds take up at most
# 64 * 2 * 2**22 = 2**29 of the 2**32 places, an eighth, so there is always room, and a seed that is too near another is simply drawn again.
MIN_GAP = 1 << 22

# How a place and a retry are mixed into the input of the avalanche function. Both are odd, so that different places (or different retries) are different inputs, and the
# avalanche function is a one-to-one map of 32 bits onto 32 bits: different inputs can never give the same seed.
_PLACE = 0x9E3779B1  # 2**32 divided by the golden ratio, the usual spreading step
_RETRY = 0x27D4EB2F

# A seed is drawn again when it is too near another; this many times at most. The chance that a draw is too near is under an eighth (see MIN_GAP), so 256 draws all failing is
# not something that happens; the limit is there so that the loop can never be endless whatever MIN_GAP is set to (a test sets it too high on purpose).
_DRAWS = 256


def _avalanche(value: int) -> int:
    """The 32-bit finalizer of MurmurHash3: every bit of the input changes about half of the bits of the output, and different inputs always give different outputs."""
    value &= _MASK
    value ^= value >> 16
    value = (value * 0x85EBCA6B) & _MASK
    value ^= value >> 13
    value = (value * 0xC2B2AE35) & _MASK
    value ^= value >> 16
    return value


def sequential_seeds(base: int, count: int) -> list[int]:
    """`base`, `base + 1`, ...: the rule of every run made before 1.32, and still the one of music versions and vector drawings."""
    return [base + i for i in range(count)]


def spread_seeds(base: int, count: int) -> list[int]:
    """The seeds of `count` pictures of a run with this base seed (the rule in the module's words).

    The first is `base`. Each later one is the avalanche of the base seed moved on by its place, drawn again (a different move) while it is nearer than `MIN_GAP` to a seed already taken.
    A seed depends on the base and on the places before it only, so asking for more pictures keeps the first ones' seeds the same: the first four of eight are the four of four.
    All seeds are in `0 .. SEED_MAX`, different from each other, and the same every time."""
    if not 0 <= base <= P.SEED_MAX:
        raise ValueError(f"A seed is between 0 and {P.SEED_MAX}, not {base}.")
    if count < 1:
        raise ValueError("A run has at least one picture.")
    taken = [base]
    for place in range(1, count):
        chosen = None
        for draw in range(_DRAWS):
            candidate = _avalanche(base + place * _PLACE + draw * _RETRY)
            if all(abs(candidate - seed) >= MIN_GAP for seed in taken):
                chosen = candidate
                break
        if chosen is None:  # (not reachable with the real MIN_GAP) the first draw that is at least a different seed, so the pictures are never the same
            chosen = _avalanche(base + place * _PLACE)
            while chosen in taken:
                chosen = (chosen + 1) & _MASK
        taken.append(chosen)
    return taken


def seeds_for(base: int, count: int, *, spread: bool) -> list[int]:
    """The seeds a run uses: `spread_seeds` for a run made with the rule of 1.32, `sequential_seeds` for any other."""
    return spread_seeds(base, count) if spread else sequential_seeds(base, count)
