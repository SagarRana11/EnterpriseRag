"""Parsing adapter (FR-ING-09). Formats without layout models (no downloads) run in unit tests;
PDF and OCR run in tests/integration/test_ingestion_parsing_live.py."""

from pathlib import Path

import pytest

from app.modules.ingestion.parsing import (
    DoclingParser,
    EncryptedDocumentError,
    ParseError,
)
from app.modules.ingestion.schemas import ParsedDocument
from tests.unit.auth_fakes import sync
from tests.unit.ingestion_fakes import FakeParser

FIX = Path(__file__).parents[1] / "fixtures" / "ingestion"
parser = DoclingParser()


async def _parse(name: str) -> ParsedDocument:
    return await parser.parse((FIX / name).read_bytes(), name)


@pytest.mark.parametrize(
    ("name", "needle"),
    [
        ("sample.docx", "password manager"),
        ("sample.html", "Book flights"),
        ("sample.md", "Login bug fixed"),
        ("sample.txt", "office closes"),
        ("sample.csv", "|"),
        ("sample.xlsx", "|"),
        ("sample.pptx", "Revenue grew"),
    ],
)
@sync
async def test_ac_ing_01_format_parses_to_text(name: str, needle: str) -> None:
    doc = await _parse(name)
    assert needle in doc.text


@sync
async def test_ac_ing_01_section_path_tracks_headings() -> None:
    doc = await _parse("sample.docx")
    body = next(e for e in doc.elements if "password manager" in e.text)
    assert body.kind == "text"
    assert body.section[-1] == "Security"


@sync
async def test_ac_ing_01_parsed_json_round_trips() -> None:
    doc = await _parse("sample.md")
    again = ParsedDocument.model_validate_json(doc.model_dump_json())
    assert again == doc
    assert again.schema_version == 1


@sync
async def test_ac_ing_01_garbage_raises_parse_error() -> None:
    with pytest.raises(ParseError):
        await parser.parse(b"\x00\x01not a docx", "broken.docx")


@sync
async def test_ac_ing_01_encrypted_pdf_is_not_retryable() -> None:
    data = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<</Encrypt 2 0 R>>\n%%EOF"
    with pytest.raises(EncryptedDocumentError):
        await parser.parse(data, "locked.pdf")


@sync
async def test_fake_parser_queues_errors() -> None:
    fake = FakeParser()
    fake.errors.append(ParseError("boom"))
    with pytest.raises(ParseError):
        await fake.parse(b"", "a.pdf")
    assert (await fake.parse(b"", "a.pdf")).text == "fake"


def test_ac_ing_01_section_path_nesting_siblings_and_title_reset() -> None:
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel

    from app.modules.ingestion.parsing import to_parsed

    d = DoclingDocument(name="t")
    d.add_title(text="T")
    d.add_heading(text="A", level=1)
    d.add_heading(text="A1", level=2)
    d.add_text(label=DocItemLabel.TEXT, text="x")
    d.add_heading(text="A2", level=2)
    d.add_text(label=DocItemLabel.TEXT, text="y")
    d.add_heading(text="B", level=1)
    d.add_text(label=DocItemLabel.TEXT, text="z")
    d.add_title(text="U")
    d.add_text(label=DocItemLabel.TEXT, text="w")
    sections = {e.text: e.section for e in to_parsed(d).elements if e.kind == "text"}
    assert sections == {
        "x": ["T", "A", "A1"],
        "y": ["T", "A", "A2"],
        "z": ["T", "B"],
        "w": ["U"],
    }


def test_ac_ing_01_failed_status_raises_parse_error() -> None:
    from types import SimpleNamespace

    from docling.datamodel.base_models import ConversionStatus

    p = DoclingParser()
    p._converter = SimpleNamespace(
        convert=lambda *a, **k: SimpleNamespace(status=ConversionStatus.FAILURE)
    )
    with pytest.raises(ParseError, match="failure"):
        p._parse_sync(b"x", "a.md")
