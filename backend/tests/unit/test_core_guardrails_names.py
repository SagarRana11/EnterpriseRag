"""D-0209: person names come from a name finder (FR-ING-11)."""

import pytest

from app.core.guardrails.names import (
    OnnxNameFinder,
    may_hold_name,
    sentences,
    spans_of_words,
    windows,
)
from app.core.guardrails.pii import PresidioTextRedactor
from tests.unit.auth_fakes import sync
from tests.unit.name_fakes import ListedNames


@pytest.mark.parametrize(
    "text",
    ["Annex A. Contacts by location", "Annex B. Signed confirmation", "2. Joining Meridora"],
)
@sync
async def test_d_0209_headings_are_kept(text: str) -> None:
    out = await PresidioTextRedactor(names=ListedNames()).redact_texts([text])
    assert out.texts == [text] and out.entities == []


@sync
async def test_d_0209_found_name_and_other_identifiers_are_masked() -> None:
    redactor = PresidioTextRedactor(names=ListedNames("Ravi Kumar"))
    out = await redactor.redact_texts(["Contact Ravi Kumar, ravi@example.com"])
    assert out.texts == ["Contact <PERSON>, <EMAIL_ADDRESS>"]
    assert out.entities == ["EMAIL_ADDRESS", "PERSON"]


@sync
async def test_d_0209_single_words_from_the_finder_are_kept() -> None:
    out = await PresidioTextRedactor(names=ListedNames("Karta")).redact_texts(["The Karta Signs"])
    assert out.texts == ["The Karta Signs"]


REGISTER = (
    "| Identity | Identity | Position |\n"
    "|---|---|---|\n"
    "| ID | Name | Job title |\n"
    "| 1 | Priya Sharma | Branch Manager |\n"
    "| 2 | Ravi Kumar | Senior Associate |\n"
    "| 3 | Kala Palla | Senior Associate |"
)


@sync
async def test_d_0209_a_name_column_is_masked_whole() -> None:
    redactor = PresidioTextRedactor(names=ListedNames("Priya Sharma", "Ravi Kumar"))
    (out,) = (await redactor.redact_texts([REGISTER])).texts
    assert out.count("<PERSON>") == 3 and "Kala Palla" not in out
    assert "Branch Manager" in out and "| ID | Name | Job title |" in out
    assert [r.count("|") for r in out.split("\n")] == [4] * 6


@sync
async def test_d_0209_a_name_column_of_products_is_kept() -> None:
    table = "| Name | Fee |\n|---|---|\n| Premium Savings | 10 |\n| Gold Card | 20 |"
    assert (await PresidioTextRedactor(names=ListedNames()).redact_texts([table])).texts == [table]


@sync
async def test_d_0209_only_text_that_can_hold_a_name_is_analysed_and_once() -> None:
    names = ListedNames()
    await PresidioTextRedactor(names=names).redact_texts(
        ["12,500", "no capitals here", "Ravi Kumar", "Ravi Kumar", "| Ravi Kumar | 5 |"]
    )
    assert names.asked == ["Ravi Kumar"]


@sync
async def test_d_0209_name_in_a_padded_cell_keeps_the_padding() -> None:
    row = "|  Ravi Kumar, Pune   | 5 |"
    out = await PresidioTextRedactor(names=ListedNames("Ravi Kumar")).redact_texts([row])
    assert out.texts == ["|  <PERSON>, Pune   | 5 |"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Owner:Ravi Kumar", True),
        ("by S. Venkataraman", True),
        ("Élodie Durand", True),
        ("Neel D’Alia", True),
        ("Ravi", False),
        ("Ravi, Kumar", False),
        ("leave policy", False),
    ],
)
def test_d_0209_may_hold_name(text: str, expected: bool) -> None:
    assert may_hold_name(text) is expected


@sync
async def test_d_0209_name_with_a_curly_apostrophe_is_masked() -> None:
    out = await PresidioTextRedactor(names=ListedNames("Neel D’Alia")).redact_texts(["Neel D’Alia"])
    assert out.texts == ["<PERSON>"]


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("Ask Ravi Kumar. He knows.", ["Ask Ravi Kumar. ", "He knows."]),
        ("By S. Rao and Dr. Mehta", ["By S. Rao and Dr. Mehta"]),
        ("Title\n\nBody text", ["Title\n\n", "Body text"]),
        ("", []),
    ],
)
def test_d_0210_sentences(text: str, parts: list[str]) -> None:
    assert [text[a:b] for a, b in sentences(text)] == parts


def test_d_0210_each_sentence_is_read_once_and_spans_stay_in_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finder, model = OnnxNameFinder(), ListedNames("Ravi Kumar")
    monkeypatch.setattr(finder, "_run", model.find)
    first = "No names here. Ask Ravi Kumar today."
    second = "Another start. Ask Ravi Kumar today."
    for text in (first, second, first):
        ((start, end),) = finder.find([text])[0]
        assert text[start:end] == "Ravi Kumar"
    assert model.asked == ["Ask Ravi Kumar today."]


def test_d_0209_word_labels_become_spans() -> None:
    text = "Met John Smith, Ravi Kumar and S. Rao."
    person = {4, 9, 16, 21, 31, 34}  # start of each name word
    spans = spans_of_words(text, lambda start, end: start in person)
    assert [text[a:b] for a, b in spans] == ["John Smith", "Ravi Kumar", "S. Rao"]


@pytest.mark.parametrize("count", [0, 1, 256, 257, 700, 5000])
def test_d_0209_windows_cover_every_token_once(count: int) -> None:
    kept: list[int] = []
    for start, end, first, last in windows(count):
        assert start <= first <= last <= end and end - start <= 256
        kept += range(first, last)
    assert kept == list(range(count))


@pytest.mark.parametrize(
    ("text", "value"),
    [("My phone number is 98765 43210", "98765 43210"), ("SSN 078-05-1120", "078-05-1120")],
)
@sync
async def test_d_0212_context_words_count_without_a_spacy_model(text: str, value: str) -> None:
    (out,) = (await PresidioTextRedactor(names=ListedNames()).redact_texts([text])).texts
    assert value not in out
