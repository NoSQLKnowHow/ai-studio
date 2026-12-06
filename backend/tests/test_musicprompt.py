"""The description builder (DESIGN.md §26.2). The same golden cases are in frontend/src/music.test.ts."""

from __future__ import annotations

import pytest

from studio.musicprompt import GOLDEN, GOLDEN_PLAIN, INSTRUMENTAL_LYRICS, build_description, build_plain_description, key_sentence
from studio import presets as P


@pytest.mark.parametrize("fields,instrumental,expected", GOLDEN)
def test_the_description_is_built_the_same_way_on_both_sides(fields, instrumental, expected):
    assert build_description(fields, instrumental) == expected


@pytest.mark.parametrize("fields,instrumental,expected", GOLDEN_PLAIN)
def test_the_plain_description_is_built_the_same_way_on_both_sides(fields, instrumental, expected):
    """The style of Stable Audio 3.0's and ACE-Step 1.5's cards (DESIGN.md §51.2); the same cases are in frontend/src/music.test.ts."""
    assert build_plain_description(fields, instrumental) == expected


def test_the_plain_description_never_names_what_must_not_be_there():
    """"no vocals" in a description names the thing it asks to leave out, which can bring it; the instrumental is said as what it is."""
    for fields, instrumental, _ in GOLDEN_PLAIN:
        text = build_plain_description(fields, instrumental).lower()
        assert instrumental is False or ("no vocals" not in text and "without" not in text and "singing" not in text and "vocal" not in text)


@pytest.mark.parametrize("key,expected", [
    ("C major", "key is C, and scale is major."), ("F# minor", "key is F#, and scale is minor."),
    ("Bb Dorian", "key is Bb, and scale is Dorian."), ("A", "key is A."), ("  e   natural minor ", "key is e, and scale is natural minor."),
    ("", ""), ("   ", ""),
])
def test_a_key_becomes_a_key_and_a_scale(key, expected):
    assert key_sentence(key) == expected


def test_the_instrumental_wording_is_the_one_the_server_and_the_spec_use():
    assert INSTRUMENTAL_LYRICS == P.INSTRUMENTAL_LYRICS == "[Instrumental]"
    from studio.musicprompt import INSTRUMENTAL_PHRASE
    assert INSTRUMENTAL_PHRASE == P.INSTRUMENTAL_PHRASE == "Instrumental, no vocals."
