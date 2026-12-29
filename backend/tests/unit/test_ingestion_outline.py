"""FR-ING-21, FR-ING-22: numbered headings nest, table captions come before their table."""

from typing import Any

import pytest

from app.modules.ingestion.parsing import (
    _captions_before_tables,
    _Rec,
    _section_paths,
    to_parsed,
)

LONG = "3. " + "word " * 13 + "word"


def _head(text: str, level: int = 1, grid: bool = False, boxed: bool = True) -> _Rec:
    return _Rec("heading", text, 1, (1, 0, 0, 1, 1) if boxed else None, level, grid=grid)


def _paths(recs: list[_Rec]) -> list[str]:
    keep = {i for i, r in enumerate(recs) if r.level <= 0}
    return [" > ".join(p) for p in _section_paths(recs, keep)]


@pytest.mark.parametrize(
    ("heads", "expected"),
    [
        (["1. A", "1.1 B", "2. D", "2.1 E"], ["1. A", "1. A > 1.1 B", "2. D", "2. D > 2.1 E"]),
        (["1 A", "1.1 B", "1.1.1 C"], ["1 A", "1 A > 1.1 B", "1 A > 1.1 B > 1.1.1 C"]),
        (["1. A", "1.1 B", "2.1 C"], ["1. A", "1. A > 1.1 B", "2.1 C"]),
        (["2. A", "2.1 X", "2.75 Lakh and more"], ["2. A", "2. A > 2.1 X", "2.75 Lakh and more"]),
        (["2024 results", "2025 plan"], ["2024 results", "2025 plan"]),
        (["1. A", "1.5% fee"], ["1. A", "1.5% fee"]),
        (["1. A", "1.1 B", "Annex", "1.1 Z"], ["1. A", "1. A > 1.1 B", "Annex", "1.1 Z"]),
        (["3. A", "3.1 B", "Note", "3.2 C"], ["3. A", "3. A > 3.1 B", "Note", "3. A > 3.2 C"]),
        (
            ["3. A", "3.1 B", "1. Item", "3.2 C"],
            ["3. A", "3. A > 3.1 B", "1. Item", "3. A > 3.2 C"],
        ),
        # FR-FIG-09 turns this long "3." into text, so it cannot hold "3.1".
        (["2. A", LONG, "3.1 B"], ["2. A", LONG, "3.1 B"]),
        (["1. A", "1.1 B", "1. A", "1.1 B"], ["1. A", "1. A > 1.1 B", "1. A", "1. A > 1.1 B"]),
    ],
)
def test_ac_ing_16_numbers_set_the_section(heads: list[str], expected: list[str]) -> None:
    assert _paths([_head(h) for h in heads]) == expected


def test_ac_ing_16_real_levels_are_kept() -> None:
    recs = [_head("1. A", 1, boxed=False), _head("1.1 B", 3, boxed=False)]
    assert _paths(recs) == ["1. A", "1. A > 1.1 B"]
    recs = [_head("9. A", 2), _head("9.1 F", 2), _head("A. Farm", 3), _head("9.2 G", 2)]
    assert _paths(recs) == ["9. A", "9. A > 9.1 F", "9. A > 9.1 F > A. Farm", "9. A > 9.2 G"]


def test_ac_ing_16_sheet_or_title_ends_the_numbering() -> None:
    for level in (-1, 0):
        assert _paths([_head("1. A"), _head("New", level), _head("1.1 B")])[-1] == "New > 1.1 B"


def test_ac_ing_16_tall_headings_do_not_swallow_later_chapters() -> None:
    recs = [_head("T", 0), _head("4. P"), _head("5. Q", 0), _head("6. R"), _head("6.1 b")]
    assert _paths(recs) == ["T", "T > 4. P", "T > 5. Q", "T > 6. R", "T > 6. R > 6.1 b"]
    recs = [_head("10. A"), _head("10.2 b"), _head("10.2.2 c", 0), _head("11. D")]
    assert _paths(recs)[2:] == ["10. A > 10.2 b > 10.2.2 c", "11. D"]


def test_ac_ing_16_numbered_cards_stay_under_their_page_title() -> None:
    recs = [_head("01 Frames", 0), _head("02 Road", grid=True), _head("2. Gravel", grid=True)]
    assert _paths(recs) == ["01 Frames", "01 Frames > 02 Road", "01 Frames > 2. Gravel"]


def _table(top: float, bottom: float, *captions: str) -> _Rec:
    return _Rec("table", "T", 1, (1, 0, top, 100, bottom), captions=captions)


def _text(ref: str, top: float, bottom: float, page: int = 1, kind: str = "text") -> _Rec:
    return _Rec(kind, ref, page, (page, 0, top, 100, bottom), ref=ref)


@pytest.mark.parametrize(
    ("recs", "expected"),
    [
        ([_table(20, 50, "c"), _text("c", 5, 15)], ["c", "T"]),
        ([_text("c", 5, 15), _table(20, 50, "c")], ["c", "T"]),
        ([_table(30, 50, "a", "b"), _text("a", 5, 10), _text("b", 12, 20)], ["a", "b", "T"]),
        ([_table(20, 50, "c"), _text("c", 55, 60), _table(65, 90)], ["T", "c", "T"]),
        ([_table(20, 50, "c"), _text("c", 5, 15, page=2)], ["T", "c"]),
        ([_table(20, 50, "c"), _text("c", 5, 15, kind="heading")], ["T", "c"]),
    ],
)
def test_ac_ing_17_only_a_caption_above_its_table_moves(
    recs: list[_Rec], expected: list[str]
) -> None:
    assert [r.text for r in _captions_before_tables(recs)] == expected


def test_ac_ing_16_17_docling_document_end_to_end() -> None:
    from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
    from docling_core.types.doc.common.reference import ProvenanceItem
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.items.table.table_data import TableCell, TableData
    from docling_core.types.doc.labels import DocItemLabel

    doc: Any = DoclingDocument(name="handbook")
    doc.add_page(page_no=1, size=Size(width=600, height=800))

    def at(top: float, bottom: float) -> ProvenanceItem:
        origin = CoordOrigin.BOTTOMLEFT
        box = BoundingBox(l=50, t=800 - top, r=300, b=800 - bottom, coord_origin=origin)
        return ProvenanceItem(page_no=1, bbox=box, charspan=(0, 0))

    doc.add_heading("2. Joining", prov=at(10, 25))
    doc.add_heading("2.1 Bonus", prov=at(30, 42))
    doc.add_text(DocItemLabel.TEXT, "You receive a bonus.", prov=at(50, 60))
    cells = [
        TableCell(
            text=t,
            start_row_offset_idx=r,
            end_row_offset_idx=r + 1,
            start_col_offset_idx=c,
            end_col_offset_idx=c + 1,
        )
        for r, row in enumerate((("By", "You"), ("Day 1", "Sign")))
        for c, t in enumerate(row)
    ]
    table = doc.add_table(TableData(table_cells=cells, num_rows=2, num_cols=2), prov=at(90, 150))
    caption = doc.add_text(DocItemLabel.CAPTION, "Table 1: First month", prov=at(70, 82))
    table.captions.append(caption.get_ref())

    elements = to_parsed(doc).elements

    assert [e.kind for e in elements[-2:]] == ["text", "table"]
    assert elements[-2].text == "Table 1: First month"
    assert elements[-1].section == ["2. Joining", "2.1 Bonus"]
