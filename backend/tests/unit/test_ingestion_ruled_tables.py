"""Tables with drawn borders (FR-ING-09, D-0201). The PDF is written here and Docling's guess is
built by hand, so no layout model is needed."""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData

from app.modules.ingestion.ruled_tables import Char, Line, build_grid, use_drawn_borders

XS = [50, 110, 170, 230]
YS = [300, 260, 240, 220]


def _text(x: float, y: float, text: str, size: float = 9, rotated: bool = False) -> str:
    matrix = f"0 1 -1 0 {x} {y}" if rotated else f"1 0 0 1 {x} {y}"
    return f"BT /F1 {size} Tf {matrix} Tm ({text}) Tj ET\n"


def _box(x0: float, y0: float, x1: float, y1: float) -> str:
    return f"{x0} {y0} {x1 - x0} {y1 - y0} re S\n"


def _pdf(content: str) -> bytes:
    objects = [
        "<</Type/Catalog/Pages 2 0 R>>",
        "<</Type/Pages/Kids[3 0 R]/Count 1>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 400]/Contents 4 0 R"
        "/Resources<</Font<</F1 5 0 R>>>>>>",
        f"<</Length {len(content)}>>\nstream\n{content}endstream",
        "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = "%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n"
    start = len(out)
    out += "xref\n0 6\n0000000000 65535 f \n" + "".join(f"{o:010} 00000 n \n" for o in offsets)
    return (out + f"trailer<</Size 6/Root 1 0 R>>\nstartxref\n{start}\n%%EOF").encode("latin-1")


def _bands(top: str = "") -> bytes:
    """Grade (two rows deep) | Pune over Min and Max, with the city written upwards."""
    content = _box(50, 240, 110, 300) + _box(110, 260, 230, 300)
    content += _box(110, 240, 170, 260) + _box(170, 240, 230, 260)
    content += "".join(_box(a, 220, b, 240) for a, b in zip(XS, XS[1:], strict=False))
    content += _text(55, 270, "Grade") + _text(170, 263, "Pune", rotated=True)
    content += _text(115, 246, "Min") + _text(175, 246, "Max")
    content += _text(55, 226, "G1") + _text(115, 226, "3.2") + _text(175, 226, "5.0")
    return _pdf(content + top)


def _doc(rows: list[list[str]], bottom: float = 220) -> DoclingDocument:
    """What Docling made of the table: evenly spaced cells, first row as header."""
    n, m = len(rows), len(rows[0])
    high, wide = (300 - bottom) / n, 180 / m
    cells = [
        TableCell(
            text=text,
            start_row_offset_idx=r,
            end_row_offset_idx=r + 1,
            start_col_offset_idx=c,
            end_col_offset_idx=c + 1,
            column_header=r == 0,
            bbox=BoundingBox(
                l=50 + c * wide,
                r=50 + (c + 1) * wide,
                t=300 - r * high,
                b=300 - (r + 1) * high,
                coord_origin=CoordOrigin.BOTTOMLEFT,
            ),
        )
        for r, row in enumerate(rows)
        for c, text in enumerate(row)
    ]
    doc = DoclingDocument(name="t")
    doc.add_page(page_no=1, size=Size(width=400, height=400))
    box = BoundingBox(l=50, r=230, t=300, b=bottom, coord_origin=CoordOrigin.BOTTOMLEFT)
    doc.add_table(
        data=TableData(num_rows=n, num_cols=m, table_cells=cells),
        prov=ProvenanceItem(page_no=1, bbox=box, charspan=(0, 0)),
    )
    return doc


def _rows(doc: DoclingDocument) -> list[list[str]]:
    lines = doc.tables[0].export_to_markdown(doc=doc).strip().split("\n")
    return [[c.strip() for c in line.strip("|").split("|")] for line in lines if "---" not in line]


def test_ac_ing_01_grouped_rotated_header_is_read_from_the_borders() -> None:
    doc = _doc([["Grade Pune", "Min Max"], ["G1 3.2", "5.0"]])
    assert use_drawn_borders(doc, _bands()) == 1
    assert _rows(doc) == [["Grade", "Pune - Min", "Pune - Max"], ["G1", "3.2", "5.0"]]


def test_ac_ing_01_footnote_mark_does_not_become_a_digit_of_the_value() -> None:
    doc = _doc([["Grade Pune", "Min Max"], ["G1 3.2", "5.0 1"]])
    assert use_drawn_borders(doc, _bands(_text(187.6, 229, "1", size=5))) == 1
    assert _rows(doc)[1] == ["G1", "3.2", "5.0 1"]


def test_ac_ing_01_text_the_grid_lacks_keeps_doclings_table() -> None:
    before = [["Grade Pune", "Min Max"], ["G1 3.2", "5.0 note"]]
    doc = _doc(before)
    assert use_drawn_borders(doc, _bands()) == 0
    assert _rows(doc) == before


def test_ac_ing_01_missing_inner_border_keeps_doclings_table() -> None:
    content = "".join(_box(a, 280, b, 300) for a, b in zip(XS, XS[1:], strict=False))
    content += "".join(_box(a, 260, b, 280) for a, b in zip(XS, XS[1:], strict=False))
    content += _box(50, 240, 230, 260)
    before = [["A", "B", "C"], ["d", "e", "f"], ["g", "h", "i"]]
    for r, row in enumerate(before):
        content += "".join(_text(XS[c] + 5, 286 - 20 * r, t) for c, t in enumerate(row))
    doc = _doc(before, bottom=240)
    assert use_drawn_borders(doc, _pdf(content)) == 0
    assert _rows(doc) == before


def test_ac_ing_01_table_without_borders_keeps_doclings_table() -> None:
    before = [["Grade", "Min"], ["G1", "3.2"]]
    doc = _doc(before)
    assert use_drawn_borders(doc, _pdf(_text(55, 270, "Grade Min") + _text(55, 226, "G1 3.2"))) == 0
    assert _rows(doc) == before


def _lines(at: list[int], lo: int, hi: int) -> list[Line]:
    return [Line(a, lo, hi) for a in at]


def test_build_grid_merges_cells_only_where_a_border_is_absent() -> None:
    across = [Line(300, 50, 230), Line(260, 110, 230), Line(240, 50, 230), Line(220, 50, 230)]
    down = [Line(50, 220, 300), Line(110, 220, 300), Line(170, 220, 260), Line(230, 220, 300)]
    grid = build_grid(across, down, [Char("x", 80, 280), Char("y", 200, 230)])
    assert grid is not None and (grid.rows, grid.cols) == (3, 3)
    spans = {(c.row, c.col, c.row_end, c.col_end): c.text for c in grid.cells}
    assert spans[(0, 0, 2, 1)] == "x" and (0, 1, 1, 3) in spans and spans[(2, 2, 3, 3)] == "y"


@pytest.mark.parametrize("drop", ["outer", "sliver"])
def test_build_grid_refuses_borders_that_do_not_close(drop: str) -> None:
    across, down = _lines(YS, 50, 230), _lines(XS, 220, 300)
    if drop == "outer":
        down[-1] = Line(230, 240, 300)
    else:
        down.append(Line(173, 220, 300))
    assert build_grid(across, down, []) is None
