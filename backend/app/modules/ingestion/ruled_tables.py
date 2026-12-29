"""Tables with drawn cell borders (FR-ING-09, D-0201). Docling guesses rows and columns from the
page image, and on a wide table with rotated headers it merges cells and moves values to the wrong
column. When the PDF itself draws every border and holds the text, the cells are read from those
lines instead. Any doubt (no full grid, text missing, scan) keeps Docling's table."""

import ctypes
import logging
import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

# PDF points. Borders of neighbouring cells are often drawn twice, slightly apart.
_SNAP = 2.0
# Docling's table box may cut the outer border.
_MARGIN = 6.0
# A border drawn in pieces has small gaps where lines cross.
_COVERED = 0.9
# Rows or columns thinner than this come from borders that do not line up, not from cells.
_MIN_CELL = 5.0
# A footnote mark is set smaller than the number before it: "$0.04" and a raised "1".
_SIZE_CHANGE = 0.85
# A page with more path objects is a drawing; reading them all is slow.
_MAX_PATHS = 20_000


@dataclass(frozen=True)
class Line:
    """A horizontal (`at` = y) or vertical (`at` = x) border from `lo` to `hi`."""

    at: float
    lo: float
    hi: float


@dataclass(frozen=True)
class Char:
    text: str
    # Centre; None for the spaces and line breaks PDFium adds between words.
    x: float | None = None
    y: float | None = None
    size: float = 0.0


@dataclass(frozen=True)
class Cell:
    row: int
    col: int
    row_end: int
    col_end: int
    text: str


@dataclass(frozen=True)
class Grid:
    # Row edges run from the top of the page down, column edges from left to right.
    ys: list[float]
    xs: list[float]
    cells: list[Cell]

    @property
    def rows(self) -> int:
        return len(self.ys) - 1

    @property
    def cols(self) -> int:
        return len(self.xs) - 1


def _edges(lines: Iterable[Line]) -> list[float]:
    groups: list[list[float]] = []
    for at in sorted(line.at for line in lines):
        if groups and at - groups[-1][-1] <= _SNAP:
            groups[-1].append(at)
        else:
            groups.append([at])
    return [sum(g) / len(g) for g in groups]


def _drawn(lines: list[Line], at: float, lo: float, hi: float) -> bool:
    """Lines at `at` cover nearly all of lo..hi."""
    spans = sorted(
        (max(line.lo, lo), min(line.hi, hi)) for line in lines if abs(line.at - at) <= _SNAP
    )
    covered, end = 0.0, lo
    for a, b in spans:
        if b > end:
            covered += b - max(a, end)
            end = b
    return covered >= _COVERED * (hi - lo)


def _index(edges: list[float], value: float) -> int | None:
    return next((i for i in range(len(edges) - 1) if edges[i] <= value < edges[i + 1]), None)


def build_grid(horizontal: list[Line], vertical: list[Line], chars: list[Char]) -> Grid | None:
    """Cells of a fully bordered table; None unless the borders form a complete grid."""
    up, xs = _edges(horizontal), _edges(vertical)
    rows, cols = len(up) - 1, len(xs) - 1
    if rows < 2 or cols < 2:
        return None
    if any(b - a < _MIN_CELL for edges in (up, xs) for a, b in zip(edges, edges[1:], strict=False)):
        return None
    ys = up[::-1]
    # across[r][c]: border above row r at column c; down[r][c]: border left of column c in row r.
    across = [
        [_drawn(horizontal, ys[r], xs[c], xs[c + 1]) for c in range(cols)] for r in range(rows + 1)
    ]
    down = [
        [_drawn(vertical, xs[c], ys[r + 1], ys[r]) for c in range(cols + 1)] for r in range(rows)
    ]
    if not (all(across[0]) and all(across[rows]) and all(d[0] and d[cols] for d in down)):
        return None

    owner: dict[tuple[int, int], tuple[int, int]] = {}
    boxes: dict[tuple[int, int], tuple[int, int]] = {}
    for r in range(rows):
        for c in range(cols):
            if (r, c) in owner:
                continue
            c_end = c + 1
            while c_end < cols and not down[r][c_end]:
                c_end += 1
            r_end = r + 1
            while r_end < rows and not any(across[r_end][c:c_end]):
                r_end += 1
            spots = [(i, j) for i in range(r, r_end) for j in range(c, c_end)]
            # A merged cell is a closed rectangle with no line inside.
            if any(s in owner for s in spots) or not all(
                down[i][c] and down[i][c_end] and not any(down[i][j] for j in range(c + 1, c_end))
                for i in range(r, r_end)
            ):
                return None
            if not (all(across[r][c:c_end]) and all(across[r_end][c:c_end])):
                return None
            owner.update(dict.fromkeys(spots, (r, c)))
            boxes[(r, c)] = (r_end, c_end)

    # The PDF's own character order reads rotated text correctly; positions would not.
    texts: dict[tuple[int, int], list[str]] = {key: [] for key in boxes}
    last: tuple[int, int] | None = None
    size = 0.0
    for ch in chars:
        if ch.x is None or ch.y is None:
            if last is not None:
                texts[last].append(" ")
            continue
        row, col = _index(up, ch.y), _index(xs, ch.x)
        spot = None if row is None or col is None else owner[(rows - 1 - row, col)]
        if spot is not None:
            if spot != last or min(size, ch.size) < _SIZE_CHANGE * max(size, ch.size):
                texts[spot].append(" ")
            texts[spot].append(ch.text)
            size = ch.size
        last = spot
    return Grid(
        ys=ys,
        xs=xs,
        cells=[
            Cell(r, c, r_end, c_end, " ".join("".join(texts[(r, c)]).split()))
            for (r, c), (r_end, c_end) in boxes.items()
        ],
    )


def _path_lines(obj: Any) -> tuple[list[Line], list[Line]]:
    """Horizontal and vertical borders of one path: its stroked edges, or a thin filled bar."""
    import pypdfium2.raw as raw  # type: ignore[import-untyped]

    fill, stroke = ctypes.c_int(), ctypes.c_int()
    if not raw.FPDFPath_GetDrawMode(obj, fill, stroke) or not (fill.value or stroke.value):
        return [], []
    if not stroke.value:
        left, bottom, right, top = obj.get_bounds()
        if top - bottom <= _SNAP < right - left:
            return [Line((top + bottom) / 2, left, right)], []
        if right - left <= _SNAP < top - bottom:
            return [], [Line((left + right) / 2, bottom, top)]
        return [], []
    matrix = obj.get_matrix()
    flat: list[Line] = []
    upright: list[Line] = []
    start = here = (0.0, 0.0)

    def add(a: tuple[float, float], b: tuple[float, float]) -> None:
        if abs(a[1] - b[1]) <= 0.5 < abs(a[0] - b[0]):
            flat.append(Line((a[1] + b[1]) / 2, min(a[0], b[0]), max(a[0], b[0])))
        elif abs(a[0] - b[0]) <= 0.5 < abs(a[1] - b[1]):
            upright.append(Line((a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1])))

    for i in range(raw.FPDFPath_CountSegments(obj)):
        segment = raw.FPDFPath_GetPathSegment(obj, i)
        x, y = ctypes.c_float(), ctypes.c_float()
        raw.FPDFPathSegment_GetPoint(segment, x, y)
        point = matrix.on_point(x.value, y.value)
        kind = raw.FPDFPathSegment_GetType(segment)
        if kind == raw.FPDF_SEGMENT_MOVETO:
            start = point
        elif kind == raw.FPDF_SEGMENT_LINETO:
            add(here, point)
        here = point
        if raw.FPDFPathSegment_GetClose(segment):
            add(here, start)
            here = start
    return flat, upright


class _PageContent:
    """Borders and characters of one PDF page, in PDF points from the bottom left."""

    def __init__(self, page: Any) -> None:
        import pypdfium2.raw as raw

        self.horizontal: list[Line] = []
        self.vertical: list[Line] = []
        self.chars: list[Char] = []
        # Rotated or cropped pages: Docling's boxes use other coordinates.
        if page.get_rotation() or any(abs(v) > 0.5 for v in page.get_cropbox()[:2]):
            return
        # Lines inside form objects have their own coordinates; they are left out.
        paths = list(page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=1))
        if not paths or len(paths) > _MAX_PATHS:
            return
        for obj in paths:
            flat, upright = _path_lines(obj)
            self.horizontal += flat
            self.vertical += upright
        if not self.horizontal or not self.vertical:
            return
        text = page.get_textpage()
        matrix = raw.FS_MATRIX()
        space, end, middle = False, 0.0, 0.0
        for i in range(text.count_chars()):
            code = raw.FPDFText_GetUnicode(text, i)
            # PDFium reports a hyphen at the end of a line as 2.
            char = "-" if code == 2 else chr(code)
            if char.isspace() or ord(char) < 32:
                # A space PDFium added itself counts only if there is a gap.
                if not raw.FPDFText_IsGenerated(text, i):
                    end = float("-inf")
                space = True
                continue
            left, bottom, right, top = text.get_charbox(i)
            raw.FPDFText_GetMatrix(text, i, matrix)
            size = raw.FPDFText_GetFontSize(text, i) * math.hypot(matrix.c, matrix.d)
            y = (bottom + top) / 2
            if space and not (abs(left - end) < size / 5 and abs(y - middle) < size / 2):
                self.chars.append(Char(" "))
            self.chars.append(Char(char, (left + right) / 2, y, size))
            space, end, middle = False, right, y

    def grid(self, left: float, bottom: float, right: float, top: float) -> Grid | None:
        left, bottom, right, top = left - _MARGIN, bottom - _MARGIN, right + _MARGIN, top + _MARGIN
        return build_grid(
            [
                h
                for h in self.horizontal
                if bottom <= h.at <= top and left <= h.lo and h.hi <= right
            ],
            [v for v in self.vertical if left <= v.at <= right and bottom <= v.lo and v.hi <= top],
            self.chars,
        )


def _letters(texts: Iterable[str]) -> Counter[str]:
    return Counter(c for t in texts for c in t if c.isalnum())


def _has_empty_lane(grid: Grid) -> bool:
    """A row or column no text sits in alone: borders that do not line up, or spacing."""
    cells = [c for c in grid.cells if c.text]
    rows = {c.row for c in cells if c.row_end - c.row == 1}
    cols = {c.col for c in cells if c.col_end - c.col == 1}
    return len(rows) < grid.rows or len(cols) < grid.cols


def _joins_columns(grid: Grid, header: int, old: Any, page_height: float) -> bool:
    """A body cell of the grid holds texts Docling saw in different columns of one row: the PDF
    leaves out some borders, so its lines do not show every cell."""
    rows = grid.ys[::-1]
    seen: dict[tuple[int, int, int], int] = {}
    held = {(g.row, g.col): _letters([g.text]) for g in grid.cells}
    for c in old.table_cells:
        if c.bbox is None or not c.text.strip():
            continue
        box = c.bbox.to_bottom_left_origin(page_height)
        row = _index(rows, (box.b + box.t) / 2)
        col = _index(grid.xs, (box.l + box.r) / 2)
        if row is None or col is None:
            continue
        row = grid.rows - 1 - row
        cell = next(g for g in grid.cells if g.row <= row < g.row_end and g.col <= col < g.col_end)
        # Docling's boxes can be wrong too, so the text has to be there as well.
        if cell.row < header or _letters([c.text]) - held[(cell.row, cell.col)]:
            continue
        key = (cell.row, cell.col, c.start_row_offset_idx)
        if seen.setdefault(key, c.start_col_offset_idx) != c.start_col_offset_idx:
            return True
    return False


def _table_data(grid: Grid, old: Any, page_height: float) -> Any | None:
    """Docling table data for the grid; None when Docling's table holds text the grid lacks or
    finer rows or columns, because then the lines do not show every cell."""
    from docling.utils.text_normalization import normalize_extracted_text
    from docling_core.types.doc.items.table.table_data import TableCell, TableData

    if grid.cols < old.num_cols or grid.rows < old.num_rows or _has_empty_lane(grid):
        return None
    if _letters(c.text for c in old.table_cells) - _letters(c.text for c in grid.cells):
        return None
    # A group header ("Mumbai" over Min and Max) is as deep as its row-merged neighbours, or as
    # Docling saw it. Without one, a merged first cell is only a label over several data rows.
    first = [c for c in grid.cells if c.row == 0]
    header = 1
    if any(1 < c.col_end - c.col < grid.cols for c in first):
        header = max(c.row_end for c in first)
        bottoms = [
            c.bbox.to_bottom_left_origin(page_height).b
            for c in old.table_cells
            if c.column_header and c.bbox is not None and c.text.strip()
        ]
        if bottoms:
            middles = [(a + b) / 2 for a, b in zip(grid.ys, grid.ys[1:], strict=False)]
            header = max(header, sum(1 for y in middles if y > min(bottoms)))
    header = min(header, grid.rows - 1)
    if _joins_columns(grid, header, old, page_height):
        return None
    return TableData(
        num_rows=grid.rows,
        num_cols=grid.cols,
        table_cells=[
            TableCell(
                text=normalize_extracted_text(c.text),
                start_row_offset_idx=c.row,
                end_row_offset_idx=c.row_end,
                start_col_offset_idx=c.col,
                end_col_offset_idx=c.col_end,
                row_span=c.row_end - c.row,
                col_span=c.col_end - c.col,
                column_header=c.row < header,
            )
            for c in grid.cells
        ],
    )


def use_drawn_borders(doc: Any, data: bytes) -> int:
    """Replace the cells of each fully bordered table of a converted PDF; returns how many."""
    tables = [t for t in doc.tables if len(t.prov) == 1 and t.data.table_cells]
    if not tables:
        return 0
    import pypdfium2 as pdfium
    from docling.utils.locks import pypdfium2_lock

    replaced = 0
    # PDFium is not safe for concurrent use; Docling guards it with this lock.
    with pypdfium2_lock:
        pdf = pdfium.PdfDocument(data)
        try:
            pages: dict[int, _PageContent] = {}
            for table in tables:
                number = table.prov[0].page_no
                if number not in pages:
                    pages[number] = _PageContent(pdf[number - 1])
                height = doc.pages[number].size.height
                box = table.prov[0].bbox.to_bottom_left_origin(height)
                grid = pages[number].grid(box.l, box.b, box.r, box.t)
                new = None if grid is None else _table_data(grid, table.data, height)
                if new is not None:
                    table.data = new
                    replaced += 1
        finally:
            pdf.close()
    return replaced
