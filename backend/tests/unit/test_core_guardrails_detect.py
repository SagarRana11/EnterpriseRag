"""FR-PII-08, AC-PII-04: detection reports positions; masking them gives the recorded output."""

import json
from pathlib import Path

from app.core.guardrails.pii import Detection, PresidioTextRedactor, mask
from tests.unit.auth_fakes import sync
from tests.unit.name_fakes import ListedNames

RECORDED = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "pii" / "masked_before_split.json").read_text()
)
TEXTS = [c["text"] for c in RECORDED["cases"]]


def _redactor() -> PresidioTextRedactor:
    return PresidioTextRedactor(ListedNames(*RECORDED["names"]))


@sync
async def test_ac_pii_04_masking_equals_the_recorded_output() -> None:
    out = await _redactor().redact_texts(TEXTS)
    assert out.texts == [c["masked"] for c in RECORDED["cases"]]
    assert out.entities == RECORDED["entities"]


@sync
async def test_ac_pii_04_masking_the_detections_equals_the_recorded_output() -> None:
    found = await _redactor().detect_texts(TEXTS)
    masked = [mask(t, spans) for t, spans in zip(TEXTS, found.detections, strict=True)]
    assert masked == [c["masked"] for c in RECORDED["cases"]]


@sync
async def test_fr_pii_08_reports_type_position_and_score() -> None:
    text = "Contact Priya Sharma at priya@example.com."
    ((name, mail),) = (await _redactor().detect_texts([text])).detections
    assert (name.entity, text[name.start : name.end]) == ("PERSON", "Priya Sharma")
    assert (mail.entity, text[mail.start : mail.end]) == ("EMAIL_ADDRESS", "priya@example.com")
    assert name.score == mail.score == 1.0


@sync
async def test_fr_pii_08_table_positions_are_those_of_the_whole_text() -> None:
    text = (
        "Owners\n| ID | Owner |\n|---|---|\n| 1 |  John Smith  |\n| 2 | John Smith |\nby Ravi Kumar"
    )
    (spans,) = (await _redactor().detect_texts([text])).detections
    assert [text[d.start : d.end] for d in spans] == ["John Smith", "John Smith", "Ravi Kumar"]
    assert [d.start for d in spans] == sorted(d.start for d in spans)


@sync
async def test_fr_pii_08_neighbours_of_one_type_are_two_detections() -> None:
    text = "mail a@example.com b@example.com now"
    (spans,) = (await _redactor().detect_texts([text])).detections
    assert [text[d.start : d.end] for d in spans] == ["a@example.com", "b@example.com"]


@sync
async def test_fr_pii_08_repeated_and_empty_texts_keep_their_place() -> None:
    texts = ["", "John Smith", "nothing", "John Smith"]
    found = (await _redactor().detect_texts(texts)).detections
    assert [len(spans) for spans in found] == [0, 1, 0, 1]


def test_fr_pii_08_mask_leaves_text_without_detections() -> None:
    assert mask("a b c", []) == "a b c"
    assert mask("a b c", [Detection("X", 2, 3, 1.0)]) == "a <X> c"
