"""Docling PDF + RapidOCR on real models (FR-ING-09). First run downloads models."""

from pathlib import Path

import pytest

from app.modules.ingestion.parsing import DoclingParser
from tests.unit.auth_fakes import sync

pytestmark = pytest.mark.integration
FIX = Path(__file__).parents[1] / "fixtures" / "ingestion"
parser = DoclingParser()


@sync
async def test_ac_ing_01_pdf_keeps_pages_and_sections() -> None:
    doc = await parser.parse((FIX / "sample.pdf").read_bytes(), "sample.pdf")
    assert doc.page_count == 2
    leave = next(e for e in doc.elements if "Annual leave" in e.text)
    assert leave.page == 2
    assert leave.section[-1] == "2 Leave Policy"


@sync
async def test_ac_ing_05_scanned_pdf_yields_ocr_text_with_page() -> None:
    doc = await parser.parse((FIX / "scanned.pdf").read_bytes(), "scanned.pdf")
    assert "4200" in doc.text
    assert all(e.page == 1 for e in doc.elements)
