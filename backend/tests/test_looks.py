"""Looks (`studio/looks.py`, DESIGN.md §53): the words a look adds to a prompt, what a look may be, how they are kept, and how one is described from pictures.

What these protect, in a person's terms:
  - **what is sent is what the page showed**: `compose` is tested on the cases in `looks_contract.json`, which the page's own copy is tested on too, so the two cannot drift;
  - **a look is a few sentences and up to four pictures, and a mistake is told at its field**, all together, in words;
  - **looks are kept safely**: one file each, nothing outside the folder can be reached by an id, a damaged file does not take the list down, and there is a limit that stops a runaway;
  - **a description from pictures is read carefully**: the model's answer is checked for its shape, cleaned and cut to the limits, and a model that says something else is an error in words, not a
    broken look.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from studio import looks as L
from studio.builder.ollama import ChatPiece, OllamaError
from studio.docstore import DocStore

CONTRACT = json.loads((Path(__file__).parent / "looks_contract.json").read_text(encoding="utf-8"))
ID = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("case", CONTRACT["compose"], ids=[c["why"] for c in CONTRACT["compose"]])
def test_compose_writes_the_text_the_contract_says(case):
    assert L.compose(case["prompt"], case["look"]) == case["expect"]


def test_compose_never_touches_the_prompt_it_is_given():
    look = {"style": "ink", "character": "a cat"}
    assert L.compose("a dog", look).startswith("a dog. ")
    assert L.compose("A DOG, lying down...", look).startswith("A DOG, lying down... ")


# ---------------------------------------------------------------------------------------------------------------- checking a look
def test_a_look_is_cleaned_to_its_fields():
    clean, problems = L.check_look({"name": "  Harbour   noir ", "style": " grainy black and white ", "character": "", "pictures": [ID, ID], "extra": "ignored"})
    assert problems == []
    assert clean == {"name": "Harbour noir", "style": "grainy black and white", "character": "", "pictures": [ID]}


@pytest.mark.parametrize("data, field, words", [
    ({"style": "ink"}, "name", "Give the look a name."),
    ({"name": "x" * 61, "style": "ink"}, "name", "The name is 61 characters; the limit is 60."),
    ({"name": "x"}, "style", "needs a style or a character"),
    ({"name": "x", "style": "s" * 601}, "style", "The style is 601 characters; the limit is 600."),
    ({"name": "x", "character": "c" * 601}, "character", "The character is 601 characters; the limit is 600."),
    ({"name": "x", "style": 5}, "style", "The style must be text."),
    ({"name": "x", "style": "ink", "pictures": "nope"}, "pictures", "list of picture ids"),
    ({"name": "x", "style": "ink", "pictures": ["../etc"]}, "pictures", "list of picture ids"),
    ({"name": "x", "style": "ink", "pictures": [ID[:-1] + str(i) for i in range(5)]}, "pictures", "at most 4 pictures; this one has 5"),
])
def test_a_look_that_cannot_be_used_is_told_at_its_field(data, field, words):
    _clean, problems = L.check_look(data)
    assert any(f == field and words in message for f, message in problems), problems


def test_every_problem_is_told_at_once():
    _clean, problems = L.check_look({"name": "", "style": "s" * 700, "pictures": ["bad"]})
    assert {field for field, _ in problems} == {"name", "style", "pictures"}


def test_a_look_that_is_not_an_object_is_refused():
    assert L.check_look(["a"])[1][0][0] == "body"


# ---------------------------------------------------------------------------------------------------------------- keeping looks
@pytest.fixture
def looks(tmp_path):
    return L.LookStore(DocStore(tmp_path / "looks"))


def make(looks, name="One", **fields):
    clean, problems = L.check_look({"name": name, "style": "ink", **fields})
    assert not problems
    return looks.create(clean)


def test_a_look_is_kept_and_read_back(looks):
    made = make(looks, "Harbour", character="an old keeper")
    assert len(made["id"]) == 32 and made["created_at"].endswith("Z") and made["updated_at"].endswith("Z")
    assert looks.get(made["id"]) == made and looks.all() == [made]


def test_the_newest_look_is_first(looks):
    first = make(looks, "A")
    second = make(looks, "B")
    looks.store.put(first["id"], {**first, "created_at": "2020-01-01T00:00:00Z"})
    assert [look["name"] for look in looks.all()] == ["B", "A"] and second["id"] != first["id"]


def test_a_look_is_changed_without_changing_who_it_is(looks):
    made = make(looks, "A")
    clean, _ = L.check_look({"name": "B", "style": "oil", "pictures": []})
    changed = looks.update(made["id"], clean)
    assert changed["name"] == "B" and changed["style"] == "oil" and changed["id"] == made["id"] and changed["created_at"] == made["created_at"]
    assert looks.update("f" * 32, clean) is None


def test_a_look_is_deleted_once(looks):
    made = make(looks)
    assert looks.delete(made["id"]) is True and looks.delete(made["id"]) is False and looks.get(made["id"]) is None


def test_there_is_a_limit_on_how_many(looks, monkeypatch):
    monkeypatch.setattr(L, "LOOKS_MAX", 2)
    make(looks, "A")
    make(looks, "B")
    with pytest.raises(L.LookRefused) as caught:
        make(looks, "C")
    assert caught.value.status == 409 and caught.value.code == "too_many_looks" and "Delete one first" in caught.value.message


def test_no_id_can_name_a_file_outside_the_folder(looks, tmp_path):
    (tmp_path / "secret.json").write_text('{"name": "x"}')
    for bad in ("../secret", "..", "/etc/passwd", "a" * 31, ""):
        assert looks.get(bad) is None and looks.delete(bad) is False
    assert (tmp_path / "secret.json").exists()
    with pytest.raises(ValueError):
        looks.store.put("../secret", {"name": "x"})


def test_a_damaged_file_is_skipped_and_left_alone(looks):
    good = make(looks, "Good")
    bad = looks.store.root / f"{ID}.json"
    bad.write_text("{ not json")
    (looks.store.root / "notes.json").write_text("{}")  # (not a document id)
    (looks.store.root / f"{'e' * 32}.json").write_text("[1, 2]")  # (JSON, but not a document)
    assert looks.all() == [good] and bad.read_text() == "{ not json"


def test_a_write_is_all_or_nothing(looks, monkeypatch):
    made = make(looks, "Keep")
    import os

    def die(src, dst):
        raise OSError("disk went away")

    monkeypatch.setattr(os, "replace", die)
    with pytest.raises(OSError):
        looks.update(made["id"], {"name": "Changed"})
    monkeypatch.undo()
    assert looks.get(made["id"])["name"] == "Keep"  # the old document is whole
    assert not list(looks.store.root.glob("*.part"))  # and no half-written file is left


# ---------------------------------------------------------------------------------------------------------------- describing from pictures
def test_the_question_to_the_vision_model_carries_the_pictures_and_asks_for_json():
    messages = L.describe_messages(["AAA", "BBB"])
    assert messages[0]["role"] == "system" and "style" in messages[0]["content"] and "JSON only" in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "Describe the look of these 2 pictures.", "images": ["AAA", "BBB"]}
    assert L.describe_messages(["AAA"])[1]["content"] == "Describe the look of this picture."
    assert set(L.DESCRIBE_SCHEMA["required"]) == {"style", "character"}


def test_an_answer_is_read_cleaned_and_cut():
    got = L.read_description(json.dumps({"style": "  soft \n light  ", "character": "x" * 900}))
    assert got["style"] == "soft light" and len(got["character"]) == 600


@pytest.mark.parametrize("text", ["not json", "[]", "{}", json.dumps({"style": 1, "character": ""}), json.dumps({"style": "a"})])
def test_an_answer_that_is_not_the_asked_shape_is_an_error_in_words(text):
    with pytest.raises(OllamaError) as caught:
        L.read_description(text)
    assert caught.value.kind == "bad_answer" and "could not be read as a look" in caught.value.message


class Service:
    """The little of the builder service `describe` uses: which model, and a call that answers with pieces."""

    def __init__(self, answer):
        self.answer, self.seen = answer, None

    def model_for(self, has_pictures):
        self.seen = ("model_for", has_pictures)
        return "vision-model"

    def chat(self, model, messages, *, think, schema):
        self.chat_args = (model, messages, think, schema)
        return [ChatPiece("content", self.answer[:10]), ChatPiece("content", self.answer[10:]), ChatPiece("done")]


def test_describe_asks_the_vision_model_with_thinking_off_and_reads_the_answer():
    service = Service(json.dumps({"style": "grainy", "character": "a red fox"}))
    assert L.describe(service, ["AAA"]) == {"style": "grainy", "character": "a red fox"}
    assert service.seen == ("model_for", True)  # (the vision model, not the words-only one)
    model, messages, think, schema = service.chat_args
    assert (model, think, schema) == ("vision-model", False, L.DESCRIBE_SCHEMA) and messages[1]["images"] == ["AAA"]
