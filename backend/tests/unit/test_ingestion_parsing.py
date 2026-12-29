"""Parsing adapter (FR-ING-09). Formats without layout models (no downloads) run in unit tests;
PDF and OCR run in tests/integration/test_ingestion_parsing_live.py."""

import io
from pathlib import Path
from typing import Any

import pytest

from app.modules.ingestion.parsing import (
    DoclingParser,
    EncryptedDocumentError,
    ParseError,
)
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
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


def _doc_with_pictures() -> object:
    from docling_core.types.doc.base import BoundingBox, Size
    from docling_core.types.doc.common.reference import ImageRef, ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel
    from PIL import Image

    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=100, height=100))
    d.add_heading(text="How it works", level=1)
    d.add_text(label=DocItemLabel.TEXT, text="intro")  # keeps the heading a section (FR-FIG-09)
    img = ImageRef.from_pil(Image.new("RGB", (40, 40), "white"), dpi=72)

    def prov(side: float) -> ProvenanceItem:
        box = BoundingBox(l=0, t=0, r=side, b=side)
        return ProvenanceItem(page_no=1, bbox=box, charspan=(0, 0))

    d.add_picture(image=img, prov=prov(60))  # 36 % of the page: kept
    d.add_picture(image=img, prov=prov(10))  # 1 %: a logo, skipped
    d.add_picture(image=img)  # no geometry (DOCX/PPTX): kept
    d.add_text(label=DocItemLabel.TEXT, text="after")
    return d


def test_ac_fig_01_figures_with_page_section_and_area_floor() -> None:
    from app.modules.ingestion.parsing import to_parsed

    els = to_parsed(_doc_with_pictures(), figures=True, min_area=0.05).elements
    figs = [e for e in els if e.kind == "figure"]
    assert len(figs) == 2
    assert figs[0].page == 1 and figs[0].section == ["How it works"]
    assert all(f.image_png and f.image_png.startswith(b"\x89PNG") for f in figs)
    assert [e.kind for e in els] == ["heading", "text", "figure", "figure", "text"]


def test_ac_fig_01_figures_off_and_png_never_serialised() -> None:
    from app.modules.ingestion.parsing import to_parsed

    assert all(e.kind != "figure" for e in to_parsed(_doc_with_pictures()).elements)
    doc = to_parsed(_doc_with_pictures(), figures=True)
    assert "image_png" not in doc.model_dump_json()


@pytest.mark.parametrize("fmt", ["docx", "pptx"])
@sync
async def test_fr_fig_01_docx_pptx_pictures_become_figures(fmt: str, tmp_path: Path) -> None:
    from PIL import Image, ImageDraw

    png = tmp_path / "p.png"
    image = Image.new("RGB", (200, 120), "white")
    # Docling drops blank images, so draw a box.
    ImageDraw.Draw(image).rectangle((10, 10, 100, 60), outline="black", fill="blue")
    image.save(png)
    out = tmp_path / f"d.{fmt}"
    if fmt == "docx":
        import docx

        d = docx.Document()
        d.add_heading("Flow", level=1)
        d.add_picture(str(png))
        d.save(str(out))
    else:
        import pptx

        prs = pptx.Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = "Flow"
        slide.shapes.add_picture(str(png), 0, 0)
        prs.save(str(out))
    doc = await DoclingParser(figures=True, min_area=0.05).parse(out.read_bytes(), out.name)
    figs = [e for e in doc.elements if e.kind == "figure"]
    assert len(figs) == 1 and figs[0].image_png and figs[0].image_png.startswith(b"\x89PNG")


def _pe(kind: str, text: str, section: list[str]) -> ParsedElement:
    return ParsedElement(kind=kind, text=text, page=1, section=section)  # type: ignore[arg-type]


def test_ac_fig_07_heading_before_figure_becomes_caption() -> None:
    from app.modules.ingestion.parsing import restructure

    title = "The doctor starts the order set"
    els = [
        _pe("heading", "How it works", ["How it works"]),
        _pe("text", "Steps 1 to 3 happen inside the hospital.", ["How it works"]),
        _pe("heading", title, ["How it works", title]),
        _pe("figure", "", ["How it works", title]),
        _pe("text", "STEMI order set to case, 6 steps", ["How it works", title]),
        _pe("heading", "Three ways", ["Three ways"]),
    ]
    out = restructure(els, context_words=0)
    assert [e.kind for e in out] == ["heading", "text", "figure", "text", "heading"]
    fig = out[2]
    assert fig.caption == title and fig.section == ["How it works"]
    assert out[3].section == ["How it works"] and out[4].section == ["Three ways"]


def test_ac_fig_07_sentence_heading_becomes_text_real_headings_kept() -> None:
    from app.modules.ingestion.parsing import restructure

    s = "Today staff enter the case twice; once in the EHR"
    els = [
        _pe("heading", "Intro", ["Intro"]),
        _pe("heading", s, ["Intro", s]),
        _pe("text", "body", ["Intro", s]),
        _pe("heading", "Sub", ["Intro", "Sub"]),
        _pe("text", "more", ["Intro", "Sub"]),
    ]
    out = restructure(els, context_words=0)
    assert [(e.kind, e.section) for e in out] == [
        ("heading", ["Intro"]),
        ("text", ["Intro"]),
        ("text", ["Intro"]),
        ("heading", ["Intro", "Sub"]),
        ("text", ["Intro", "Sub"]),
    ]
    assert len(s.split()) <= 12  # demoted by the semicolon, not length


def test_ac_fig_08_figure_context_trimmed_each_side() -> None:
    from app.modules.ingestion.parsing import restructure

    before = " ".join(f"b{i}" for i in range(10))
    after = " ".join(f"a{i}" for i in range(10))
    els = [_pe("text", before, ["S"]), _pe("figure", "", ["S"]), _pe("text", after, ["S"])]
    fig = restructure(els, context_words=3)[1]
    assert fig.context == "b7 b8 b9\n...\na0 a1 a2"
    assert restructure(els, context_words=0)[1].context is None
    assert "context" not in fig.model_dump_json() and "caption" not in fig.model_dump_json()


def test_ac_fig_07_sibling_level_title_keeps_previous_section() -> None:
    from app.modules.ingestion.parsing import restructure

    t = "The doctor starts the order set"
    els = [
        _pe("heading", "How it works", ["How it works"]),
        _pe("text", "intro", ["How it works"]),
        _pe("heading", t, [t]),
        _pe("figure", "", [t]),
        _pe("text", "after", [t]),
    ]
    out = restructure(els, context_words=0)
    assert [e.section for e in out] == [["How it works"]] * 4


def test_ac_fig_07_remap_ends_at_next_heading_of_same_level() -> None:
    from app.modules.ingestion.parsing import restructure

    els = [
        _pe("heading", "A", ["A"]),
        _pe("text", "intro", ["A"]),
        _pe("heading", "Dup", ["Dup"]),
        _pe("figure", "", ["Dup"]),
        _pe("heading", "Dup", ["Dup"]),  # real heading with the same text later
        _pe("text", "body", ["Dup"]),
    ]
    out = restructure(els, context_words=0)
    assert [e.section for e in out][-2:] == [["Dup"], ["Dup"]]


def test_ac_fig_08_context_includes_caption() -> None:
    from app.modules.ingestion.parsing import restructure

    els = [
        _pe("heading", "Flow title", ["S", "Flow title"]),
        _pe("figure", "", ["S", "Flow title"]),
    ]
    assert restructure(els, context_words=5)[0].context == "Figure title: Flow title"


def test_ac_fig_10_wide_strip_kept_and_glyph_text_inside_dropped() -> None:
    from docling_core.types.doc.base import BoundingBox, Size
    from docling_core.types.doc.common.reference import ImageRef, ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel
    from PIL import Image

    from app.modules.ingestion.parsing import to_parsed

    def prov(x0: float, t: float, r: float, b: float) -> ProvenanceItem:
        return ProvenanceItem(page_no=1, bbox=BoundingBox(l=x0, t=t, r=r, b=b), charspan=(0, 0))

    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=100, height=100))
    img = ImageRef.from_pil(Image.new("RGB", (40, 40), "white"), dpi=72)
    d.add_text(label=DocItemLabel.TEXT, text="intro", prov=prov(0, 0, 50, 5))
    d.add_text(label=DocItemLabel.TEXT, text="7", prov=prov(40, 10, 42, 12))  # inside strip
    d.add_picture(image=img, prov=prov(10, 8, 90, 13))  # 80 % wide, 4 % area: kept
    d.add_picture(image=img, prov=prov(0, 50, 10, 60))  # 10 x 10 logo: skipped
    d.add_text(label=DocItemLabel.TEXT, text="7", prov=prov(40, 80, 42, 82))  # outside
    els = to_parsed(d, figures=True, min_area=0.05, min_width=0.4).elements
    assert [(e.kind, e.text) for e in els] == [("text", "intro"), ("figure", ""), ("text", "7")]
    assert (
        len(to_parsed(d, figures=True, min_area=0.05, min_width=0).elements) == 3
    )  # no figure kept, both "7" stay


def test_ac_fig_10_bottom_left_origin_boxes() -> None:
    from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
    from docling_core.types.doc.common.reference import ImageRef, ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel
    from PIL import Image

    from app.modules.ingestion.parsing import to_parsed

    def prov(x0: float, t: float, r: float, b: float) -> ProvenanceItem:
        box = BoundingBox(l=x0, t=t, r=r, b=b, coord_origin=CoordOrigin.BOTTOMLEFT)
        return ProvenanceItem(page_no=1, bbox=box, charspan=(0, 0))

    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=100, height=100))
    img = ImageRef.from_pil(Image.new("RGB", (40, 40), "white"), dpi=72)
    d.add_text(label=DocItemLabel.TEXT, text="7", prov=prov(40, 92, 42, 90))  # inside, t > b
    d.add_picture(image=img, prov=prov(10, 95, 90, 88))
    els = to_parsed(d, figures=True, min_area=0.05, min_width=0.4).elements
    assert [e.kind for e in els] == ["figure"]


def _layout_doc() -> object:
    """Page 1: title banner (picture behind a big heading, subtitle inside the picture),
    then a row of two cards: each card picture holds its number and title text."""
    from docling_core.types.doc.base import BoundingBox, Size
    from docling_core.types.doc.common.reference import ImageRef, ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel
    from PIL import Image

    def prov(x0: float, t: float, r: float, b: float) -> ProvenanceItem:
        return ProvenanceItem(page_no=1, bbox=BoundingBox(l=x0, t=t, r=r, b=b), charspan=(0, 0))

    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=600, height=800))
    img = ImageRef.from_pil(Image.new("RGB", (40, 40), "white"), dpi=72)
    banner = d.add_picture(image=img, prov=prov(0, 0, 600, 100))
    d.add_text(
        label=DocItemLabel.TEXT,
        text="Eight families of bike.",
        prov=prov(100, 70, 400, 80),
        parent=banner,
    )
    d.add_heading(text="02 TYPES OF BIKES", level=1, prov=prov(20, 10, 400, 70))
    for x, num, name, body in (
        (20, "01", "COMMUTER", "Light, simple and frugal for city use."),
        (320, "02", "SCOOTER", "Step-through body with small wheels and storage."),
    ):
        card = d.add_picture(image=img, prov=prov(x, 120, x + 260, 400))
        d.add_text(
            label=DocItemLabel.TEXT, text=num, prov=prov(x + 5, 125, x + 25, 135), parent=card
        )
        d.add_text(
            label=DocItemLabel.TEXT, text=name, prov=prov(x + 5, 140, x + 80, 150), parent=card
        )
        d.add_text(
            label=DocItemLabel.TEXT, text=body, prov=prov(x + 5, 300, x + 250, 310), parent=card
        )
    for i in range(3):  # ordinary headings, so 02 TYPES reads as a display heading
        d.add_heading(text=f"Note {i}", level=1, prov=prov(20, 500 + i * 60, 200, 510 + i * 60))
        d.add_text(
            label=DocItemLabel.TEXT,
            text="Body text here.",
            prov=prov(20, 520 + i * 60, 400, 530 + i * 60),
        )
    return d


def test_ac_fig_13_picture_text_kept_banner_subtitle_follows_heading() -> None:
    from app.modules.ingestion.parsing import to_parsed

    els = to_parsed(_layout_doc(), figures=True).elements
    assert els[0].kind == "heading" and els[0].text == "02 TYPES OF BIKES"
    assert (els[1].kind, els[1].text) == ("text", "Eight families of bike.")
    assert els[1].section == ["02 TYPES OF BIKES"]
    # The banner sits behind a heading that is not its own text, and the cards hold prose
    # (FR-FIG-18 containers): none of them is a figure.
    assert [e for e in els if e.kind == "figure"] == []


def test_ac_fig_14_16_numbered_cards_are_titled_and_nest_under_parent() -> None:
    from app.modules.ingestion.parsing import to_parsed

    els = to_parsed(_layout_doc(), figures=True).elements
    heads = [e for e in els if e.kind == "heading"]
    assert [h.text for h in heads[:3]] == ["02 TYPES OF BIKES", "01 COMMUTER", "02 SCOOTER"]
    assert heads[1].section == ["02 TYPES OF BIKES", "01 COMMUTER"]
    assert heads[2].section == ["02 TYPES OF BIKES", "02 SCOOTER"]
    i = els.index(heads[1])
    assert [e.kind for e in els[i : i + 2]] == ["heading", "text"]
    assert els[i + 1].section == ["02 TYPES OF BIKES", "01 COMMUTER"]
    assert heads[3].section == ["02 TYPES OF BIKES", "Note 0"]  # not under a card


def test_ac_fig_15_display_heading_is_never_a_caption() -> None:
    from app.modules.ingestion.parsing import restructure

    els = [_pe("heading", "01 ANATOMY", ["01 ANATOMY"]), _pe("figure", "", ["01 ANATOMY"])]
    assert restructure(els, 0, {0})[0].kind == "heading"
    assert restructure(els, 0)[0].kind == "figure"  # the FR-FIG-09 rule still applies


def test_ac_fig_18_chart_labels_go_to_context_not_body() -> None:
    from docling_core.types.doc.base import BoundingBox, Size
    from docling_core.types.doc.common.reference import ImageRef, ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel
    from PIL import Image

    from app.modules.ingestion.parsing import to_parsed

    def prov(x0: float, t: float, r: float, b: float) -> ProvenanceItem:
        return ProvenanceItem(page_no=1, bbox=BoundingBox(l=x0, t=t, r=r, b=b), charspan=(0, 0))

    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=600, height=800))
    img = ImageRef.from_pil(Image.new("RGB", (40, 40), "white"), dpi=72)
    d.add_heading(text="Rake and wheelbase", level=1, prov=prov(20, 10, 300, 20))
    d.add_text(
        label=DocItemLabel.TEXT, text="Steadier bikes have more rake.", prov=prov(20, 30, 300, 40)
    )
    chart = d.add_picture(image=img, prov=prov(20, 50, 400, 400))
    for text, box in (
        ("Tourer", (100, 100, 140, 110)),
        ("32", (300, 380, 312, 388)),
        ("Rake angle (degrees)", (150, 390, 260, 398)),
    ):
        d.add_text(label=DocItemLabel.TEXT, text=text, prov=prov(*box), parent=chart)
    els = to_parsed(d, figures=True).elements
    assert [e.kind for e in els] == ["heading", "text", "figure"]
    assert els[2].context == "Text printed in the figure: Tourer | 32 | Rake angle (degrees)"
    # Without figures the labels stay as text, and the axis tick is not merged into a title.
    plain = to_parsed(d, figures=False).elements
    assert "32" in [e.text for e in plain] and all(
        e.text != "32 Rake angle (degrees)" for e in plain
    )


def test_ac_fig_13_16_page_subtitle_moves_and_article_columns_are_not_a_grid() -> None:
    from docling_core.types.doc.base import BoundingBox, Size
    from docling_core.types.doc.common.reference import ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel

    from app.modules.ingestion.parsing import to_parsed

    def prov(x0: float, t: float, r: float, b: float) -> ProvenanceItem:
        return ProvenanceItem(page_no=1, bbox=BoundingBox(l=x0, t=t, r=r, b=b), charspan=(0, 0))

    long_body = "word " * 60
    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=600, height=800))
    # Docling reads the subtitle before the page title it sits beside.
    d.add_text(label=DocItemLabel.TEXT, text="Why geometry matters.", prov=prov(120, 40, 500, 50))
    d.add_heading(text="05 DYNAMICS", level=1, prov=prov(20, 10, 300, 70))
    d.add_heading(text="Intro", level=1, prov=prov(20, 80, 100, 90))
    for x, title in ((20, "Start with the job"), (300, "Brakes come first")):
        d.add_heading(text=title, level=1, prov=prov(x, 100, x + 150, 110))
        d.add_text(label=DocItemLabel.TEXT, text=long_body, prov=prov(x, 120, x + 250, 300))
    d.add_heading(text="Other", level=1, prov=prov(20, 400, 100, 410))
    els = to_parsed(d).elements
    assert [(e.kind, e.text) for e in els[:2]] == [
        ("heading", "05 DYNAMICS"),
        ("text", "Why geometry matters."),
    ]
    heads = {e.text: e.section for e in els if e.kind == "heading"}
    assert heads["Brakes come first"] == ["05 DYNAMICS", "Brakes come first"]
    assert heads["Start with the job"] == ["05 DYNAMICS", "Start with the job"]


def _workbook(sheets: dict[str, list[list[str]]]) -> bytes:
    import io

    from openpyxl import Workbook  # type: ignore[import-untyped]

    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@sync
async def test_d_0138_excel_sheet_name_is_the_section_of_its_tables() -> None:
    data = _workbook(
        {
            "Alert Rules": [["Rule", "Threshold"], ["TM-01", "10 lakh"]],
            "Risk Register": [["Risk ID", "Rating"], ["RSK-003", "High"]],
        }
    )
    doc = await parser.parse(data, "book.xlsx")
    tables = [e for e in doc.elements if e.kind == "table"]
    assert [t.section for t in tables] == [["Sheet: Alert Rules"], ["Sheet: Risk Register"]]
    assert "TM-01" in tables[0].text and "RSK-003" in tables[1].text
    heads = [e for e in doc.elements if e.kind == "heading"]
    assert [h.text for h in heads] == ["Sheet: Alert Rules", "Sheet: Risk Register"]


@sync
async def test_d_0138_table_caption_is_text_before_table_not_inside_it() -> None:
    html = (
        b"<html><body><h1>Monitoring</h1><table><caption>Table 2: Alert thresholds</caption>"
        b"<tr><th>Rule</th><th>Limit</th></tr><tr><td>TM-01</td><td>10 lakh</td></tr>"
        b"</table></body></html>"
    )
    doc = await parser.parse(html, "t.html")
    kinds = [(e.kind, e.text.split("\n")[0]) for e in doc.elements]
    i = next(i for i, (k, _) in enumerate(kinds) if k == "table")
    assert kinds[i - 1] == ("text", "Table 2: Alert thresholds")
    assert kinds[i][1].startswith("| Rule")


@sync
async def test_td_0085_text_inside_nested_layout_tables_is_kept() -> None:
    html = (
        b"<html><body><table><tr><td><table><tr><td><table><tr><td>"
        b"<h2>Chapter VI</h2><p>Updation is done once in every two years.</p>"
        b"<table><tr><th>Bank</th><th>Fee</th></tr><tr><td>Alpha</td><td>25</td></tr></table>"
        b"<p>This closes the chapter.</p>"
        b"</td></tr></table></td></tr></table></td></tr></table></body></html>"
    )
    doc = await parser.parse(html, "nested.html")
    assert "once in every two years" in doc.text and "closes the chapter" in doc.text
    (table,) = [e for e in doc.elements if e.kind == "table"]
    assert "Alpha" in table.text and "25" in table.text


def _formula_doc() -> Any:
    """Like page 4 of HR-CMP-007: a heading, a formula Docling found but did not read, text."""
    from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
    from docling_core.types.doc.common.reference import ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel

    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=600, height=800))
    d.add_heading(text="4.1 Formula", level=1)
    box = BoundingBox(l=300, t=500, r=500, b=480, coord_origin=CoordOrigin.BOTTOMLEFT)
    d.add_text(
        label=DocItemLabel.FORMULA,
        text="",
        orig="G =min (15x, 20,00,000)",
        prov=ProvenanceItem(page_no=1, bbox=box, charspan=(0, 0)),
    )
    d.add_text(label=DocItemLabel.TEXT, text="Y is the years of service.")
    return d


def _pdf(width: int = 600, height: int = 800) -> bytes:
    import pypdfium2 as pdfium  # type: ignore[import-untyped]

    pdf = pdfium.PdfDocument.new()
    pdf.new_page(width, height)
    out = io.BytesIO()
    pdf.save(out)
    pdf.close()
    return out.getvalue()


def test_ac_fig_17_unread_formula_is_cut_out_of_the_page() -> None:
    from PIL import Image

    from app.modules.ingestion.formula_images import formula_images

    doc = _formula_doc()
    images = formula_images(doc, _pdf())
    assert list(images) == [doc.texts[1].self_ref]
    width, height = Image.open(io.BytesIO(next(iter(images.values())))).size
    # 200 x 20 points with a small margin, enlarged so small digits stay legible.
    assert 600 <= width <= 640 and 60 <= height <= 80


def test_ac_fig_17_formula_kept_in_its_section_whatever_its_size() -> None:
    from app.modules.ingestion.parsing import to_parsed

    doc = _formula_doc()
    images = {doc.texts[1].self_ref: b"png"}
    els = to_parsed(
        doc, True, min_area=0.05, context_words=80, min_width=0.4, formulas=images
    ).elements
    # The heading stays a heading: it is the section title, not the formula's caption.
    assert [(e.kind, e.section) for e in els] == [
        ("heading", ["4.1 Formula"]),
        ("figure", ["4.1 Formula"]),
        ("text", ["4.1 Formula"]),
    ]
    assert els[1].image_png == b"png" and els[1].caption is None
    assert els[1].formula == "G =min (15x, 20,00,000)"
