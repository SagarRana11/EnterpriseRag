"""FR-ING-11, AC-ING-08: Presidio redaction with a listed-names finder (D-0212)."""

from typing import Literal

import pytest

from app.core.guardrails.pii import KEPT_TYPES, PresidioTextRedactor
from app.modules.ingestion.redaction import PresidioRedactor
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from tests.unit.auth_fakes import sync
from tests.unit.name_fakes import ListedNames

REDACTOR = PresidioRedactor(PresidioTextRedactor(ListedNames("John Smith")))


def _doc(*texts: str, section: list[str] | None = None) -> ParsedDocument:
    return ParsedDocument(
        page_count=1,
        elements=[ParsedElement(kind="text", text=t, page=1, section=section or []) for t in texts],
    )


@sync
async def test_ac_ing_08_email_card_person_redacted_types_recorded() -> None:
    doc = _doc(
        "Contact John Smith at john.smith@acme.com.",
        "Card 4111 1111 1111 1111 on file.",
        section=["Customer John Smith"],
    )
    out = await REDACTOR.redact(doc)
    dumped = out.document.model_dump_json()
    for value in ("John Smith", "john.smith@acme.com", "4111 1111 1111 1111"):
        assert value not in dumped
    assert "<EMAIL_ADDRESS>" in out.document.elements[0].text
    assert "<CREDIT_CARD>" in out.document.elements[1].text
    assert out.document.elements[0].section == ["Customer <PERSON>"]
    assert {"EMAIL_ADDRESS", "CREDIT_CARD", "PERSON"} <= set(out.entities)
    assert out.entities == sorted(set(out.entities))
    assert doc.elements[0].text.startswith("Contact John Smith")  # input not mutated


@sync
async def test_fr_ing_11_text_without_pii_unchanged() -> None:
    # D-0051: dates, locations, URLs and NRP are kept.
    doc = _doc(
        "Quarterly revenue grew twelve percent in March 2025.",
        "Offices of Acme Corporation in Berlin; see https://example.com for details.",
        "Job 3f2b8c1e-9d4a-4f6b-8e2a-1c5d7e9f0a3b ran on 00:1A:2B:3C:4D:5E.",
    )
    out = await REDACTOR.redact(doc)
    assert out.document == doc and out.entities == []


@pytest.mark.parametrize("kind", ["heading", "table"])
def test_fr_ing_11_kinds_and_pages_kept(kind: Literal["heading", "table"]) -> None:
    import asyncio

    doc = ParsedDocument(
        page_count=3,
        elements=[ParsedElement(kind=kind, text="Mail jane@example.org", page=3, section=[])],
    )
    out = asyncio.run(REDACTOR.redact(doc))
    e = out.document.elements[0]
    assert (e.kind, e.page, out.document.page_count) == (kind, 3, 3)
    assert "jane@example.org" not in e.text


def test_d_0052_keeps_uuid_mac() -> None:
    assert {
        "UUID",
        "MAC_ADDRESS",
        "DATE_TIME",
        "LOCATION",
        "URL",
        "NRP",
        "ORGANIZATION",
    } == KEPT_TYPES
