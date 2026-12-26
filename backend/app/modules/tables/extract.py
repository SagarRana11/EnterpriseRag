"""Typed tables from parsed output (FR-TSQ-02..06). Pure: no I/O. Input is the PII-redacted
parsed document (BR-TSQ-02)."""

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.tables.schemas import ColumnType, TableColumn

Cell = str | float | int | None

# Bump when extraction changes; the sweep then stores every document's tables again.
EXTRACTOR_VERSION = 2

_PIPE = re.compile(r"(?<!\\)\|")
_RULE = re.compile(r"^[\s|:-]*-[\s|:-]*$")
_EMPTY = {"", "-", "--", "–", "—", "na", "n/a", "n.a.", "nil"}
_TOTAL = re.compile(r"^\**(grand\s+|sub[\s-]?)?totals?\s*(\([^)]*\))?\s*:?\**$", re.I)
_NUMBER = re.compile(
    r"^(?P<neg>\()?\s*(?P<cur>₹|rs\.?|inr|usd|eur|gbp|\$|€|£)?\s*"
    r"(?P<num>[+-]?(?:\d{1,3}(?:,\d{2,3})*,\d{3}|\d+)(?:\.\d+)?)\s*(?P<pct>%)?\s*(?(neg)\))$",
    re.I,
)
_PLACEHOLDER = re.compile(r"^(tbd|tba|pending|free|waived|not applicable)$", re.I)
_CONTINUED = re.compile(r"[\s(\[-]*(continued|contd\.?|cont\.?)[)\]]*\s*$", re.I)
_YEAR = re.compile(r"^(19|20)\d\d$")
_LEADING_ZERO = re.compile(r"^0\d")
_DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d-%b-%y")
_CAPTION_WORDS = 40
_SAMPLES_ALL = 15  # up to this many distinct values are all shown to the LLM
_SAMPLES_SOME = 4
_SAMPLE_CHARS = 60
_NUMBER_CHARS = 40  # longer digit strings are no amounts


@dataclass
class ExtractedTable:
    caption: str
    section: list[str]
    page: int | None
    columns: list[TableColumn]
    rows: list[list[Cell]]
    totals: list[bool] = field(default_factory=list)


@dataclass
class Extraction:
    tables: list[ExtractedTable]
    skipped: int  # tables that stay chunk-only


@dataclass
class _Raw:
    caption: list[str]
    section: list[str]
    page: int | None
    header: list[str]
    rows: list[list[str]]
    broken: bool = False  # a part of it could not be read: a total would be wrong


def parse_number(text: str) -> tuple[float | int, str] | None:
    """(value, unit) of a cell such as `INR 25,000`, `45%` or `(1,200.50)`; None otherwise."""
    text = text.strip()
    m = _NUMBER.match(text) if len(text) <= _NUMBER_CHARS else None
    if m is None or (m["neg"] and m["num"][0] in "+-"):  # `(-5)`: which sign is meant?
        return None
    raw = m["num"].replace(",", "")
    value: float | int = float(raw) if "." in raw else int(raw)
    unit = "%" if m["pct"] else _unit(m["cur"])
    return (-value if m["neg"] else value), unit


def _unit(currency: str | None) -> str:
    cur = (currency or "").lower().rstrip(".")
    return {"₹": "INR", "rs": "INR", "$": "USD", "€": "EUR", "£": "GBP"}.get(cur, cur.upper())


def parse_date(text: str) -> str | None:
    """ISO date, or None. Formats where day and month could be swapped are not dates."""
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    try:
        return date.fromisoformat(text.strip()).isoformat()
    except ValueError:
        return None


def is_empty(text: str) -> bool:
    return text.strip().casefold() in _EMPTY


def parse_markdown(text: str) -> list[list[str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
    grid = []
    for i, line in enumerate(lines):
        if i == 1 and _RULE.match(line):
            continue
        cells = _PIPE.split(line.strip().removeprefix("|").removesuffix("|"))
        grid.append([" ".join(html.unescape(c.replace("\\|", "|")).split()) for c in cells])
    return grid


def extract_tables(doc: ParsedDocument, max_rows: int) -> Extraction:
    raws: list[_Raw] = []
    skipped = 0
    prev: ParsedElement | None = None
    title: list[str] = []  # a one-cell table just above: the title row of a sheet
    joinable = False  # the previous element was a table that was kept
    gap = False  # only empty or one-cell tables since that table
    for el in doc.elements:
        if el.kind != "table":
            joinable = gap = False
            if el.kind == "heading":
                title = []
            prev = el
            continue
        grid = parse_markdown(el.text)
        only = {c for row in grid for c in row if c}
        if len(only) == 1 and not ((joinable or gap) and parse_number(next(iter(only)))):
            title, prev, gap = [*title, *only], el, joinable or gap
            joinable = False
            continue
        rows = [r for r in grid if any(r)]
        if not rows and (joinable or gap):
            skipped, prev, joinable, gap = skipped + 1, el, False, True
            continue
        if gap and raws[-1].section == list(el.section) and _goes_on(raws[-1], rows, title):
            # The rest of the table above, after a group row or an empty table.
            raws[-1].broken = True
            title, prev = [], el
            continue
        gap = False
        # FR-TSQ-06: a page break repeats the header of the same table, or drops it.
        last = raws[-1] if joinable and raws[-1].section == list(el.section) else None
        if last and rows and (part := _next_part(last, rows)):
            more = rows[1:] if part == "header" else rows
            last.rows += more
            last.broken |= part == "unclear" or any(len(r) != len(last.header) for r in more)
            title, prev = [], el
            continue
        raw = _raw(el, grid)
        if raw is None:
            # Kept as unreadable, so that a part of it that follows is not stored alone.
            head = next((r for r in rows if len({c for c in r if c}) > 1), rows[0] if rows else [])
            raws.append(_Raw([], list(el.section), el.page, head, rows, broken=True))
            title, prev, joinable = [], el, bool(rows)
            continue
        raw.caption = [*title, *_lead_in(prev, el), *raw.caption]
        raws.append(raw)
        title, prev, joinable = [], el, True
    tables = []
    for raw in raws:
        # Fewer than 2 rows is no table; a partly stored one would give wrong totals.
        records = sum(not _is_total(r) for r in raw.rows)
        if raw.broken or records < 2 or len(raw.rows) > max_rows:
            skipped += 1
            continue
        tables.append(_typed(raw))
    return Extraction(tables, skipped)


def _next_part(last: _Raw, rows: list[list[str]]) -> Literal["header", "data", "unclear"] | None:
    """What a table right after `last` is. "header" and "data": the rest of it, with or without
    its header. None: another table, and only when that is certain. "unclear": neither may be
    stored, because a total over a part of a table is wrong and looks exact."""
    width = len(last.header)
    if all(len(r) != width for r in rows):
        return None if _separate(last, rows) else "unclear"
    if _same(rows[0], last.header):
        return "header"
    typed = _typed_columns([r for r in last.rows if len(r) == width])
    if not typed or len(rows[0]) != width:
        return "unclear"
    values = [rows[0][i] for i, _ in typed]
    above = [last.header[i] for i, _ in typed]
    known = [v for v, (_, kind) in zip(values, typed, strict=True) if _parses(v, kind)]
    if len({c for c in rows[0] if c}) == 1 and not known:
        # A title row, when a header follows; otherwise a group row inside the same table.
        rest = [r for r in rows if len({c for c in r if c}) > 1]
        # A title is written over the whole width; `North zone | | ` can be a group row.
        titled = all(rows[0]) and _own_title(last, rows[0][0])
        headed = rest and (_same(rest[0], last.header) or _is_header(rest[0], typed))
        return None if titled and headed else "unclear"
    if [v.casefold() for v in values] == [a.casefold() for a in above]:
        return None  # the same column names again under another first column
    if _names_columns(rows[0], typed):
        # `Code | Limit` or `Agra | Pending`: words over numbers can be a header or a row.
        return "unclear"
    if not known:
        return "data" if any(values) and all(is_empty(v) for v in values) else "unclear"
    if any(parse_number(h) for h in above):  # numbers can be a header here
        if not all(_YEAR.match(h) for h in above if parse_number(h)):
            return "unclear"
        # `Agra | 1950 | 2010`: other years, or amounts?
        return "unclear" if all(_YEAR.match(v) for v in known) else "data"
    # Years over an amount column could be a header; in a column of years they are data.
    in_column = [r[i] for i, _ in typed for r in last.rows if len(r) == width and r[i]]
    if all(_YEAR.match(v) for v in known) and not any(_YEAR.match(c) for c in in_column):
        return "unclear"
    return "data"


def _same(row: Sequence[str], header: Sequence[str]) -> bool:
    return [c.casefold() for c in row] == [c.casefold() for c in header]


def _own_title(last: _Raw, title: str) -> bool:
    """Not the title of the table above, repeated on the next page."""
    name = _CONTINUED.sub("", title).casefold()
    return all(_CONTINUED.sub("", c).casefold() != name for c in last.caption)


def _goes_on(last: _Raw, rows: list[list[str]], title: list[str]) -> bool:
    """After a gap: the rows belong to `last`, or nobody can tell."""
    titled = bool(title) and all(_own_title(last, t) for t in title)
    if titled and (_same(rows[0], last.header) or not _typed_columns(last.rows)):
        return False  # a title of its own makes it a separate table (FR-TSQ-06)
    return _next_part(last, rows) is not None


def _separate(last: _Raw, rows: list[list[str]]) -> bool:
    """A part of another width is another table when it has a title and a header of its own, or
    no number or date at all below a table that has them."""
    rest = [r for r in rows if len({c for c in r if c}) > 1]
    if not rest or any(len(r) != len(rest[0]) for r in rest):
        return False
    typed = _typed_columns(rest[1:])
    if typed:
        titled = len(rest) < len(rows) and all(rows[0]) and _own_title(last, rows[0][0])
        return titled and _is_header(rest[0], typed)
    plain = not any(parse_number(c) or parse_date(c) for r in rest for c in r)
    return plain and bool(_typed_columns(last.rows))


def _typed_columns(rows: Sequence[Sequence[str]]) -> list[tuple[int, ColumnType]]:
    if not rows:
        return []
    width = len(rows[0])
    kinds = [_column_type([r[i] for r in rows if len(r) == width])[0] for i in range(width)]
    return [(i, kind) for i, kind in enumerate(kinds) if kind != ColumnType.TEXT]


def _is_data(first: Sequence[str], body: Sequence[Sequence[str]]) -> bool:
    """The first row is no header: a value stands over values of its own type. Years are
    allowed over amounts."""
    for i, kind in _typed_columns([r for r in body if not _is_total(r)]):
        if is_empty(first[i]) or _PLACEHOLDER.match(first[i]):
            return True
        if not _parses(first[i], kind):
            continue
        years = all(_YEAR.match(r[i]) for r in body if not is_empty(r[i]))
        if not _YEAR.match(first[i]) or kind == ColumnType.DATE or years:
            return True
    return False


def _parses(cell: str, kind: ColumnType) -> bool:
    return (parse_number(cell) if kind == ColumnType.NUMBER else parse_date(cell)) is not None


def _names_columns(row: Sequence[str], typed: Sequence[tuple[int, ColumnType]]) -> bool:
    """A header: words over every number and date column."""
    return all(row) and all(
        re.search(r"[^\W\d_]", row[i]) and not _parses(row[i], kind) and not is_empty(row[i])
        for i, kind in typed
    )


def _is_header(row: Sequence[str], typed: Sequence[tuple[int, ColumnType]]) -> bool:
    """Names, and no remark such as `Pending` or `300 approx` in place of a value."""
    return _names_columns(row, typed) and not any(
        _PLACEHOLDER.match(row[i]) or re.match(r"\W*\d", row[i]) for i, _ in typed
    )


def _lead_in(prev: ParsedElement | None, table: ParsedElement) -> list[str]:
    if prev is None or prev.kind != "text" or prev.section != table.section:
        return []
    text = " ".join(prev.text.split())
    return [text] if text and len(text.split()) <= _CAPTION_WORDS else []


def _raw(el: ParsedElement, grid: list[list[str]]) -> _Raw | None:
    """FR-TSQ-02: skip title rows, then take the header; None when there is no clean one."""
    rows = [r for r in grid if any(r)]
    caption: list[str] = []
    while rows and rows[0][0] and len({c for c in rows[0] if c}) == 1:
        caption.append(next(c for c in rows[0] if c))
        rows = rows[1:]
    if not rows:
        return None
    header = rows[0]
    names = [h.casefold() for h in header]
    if len(header) < 2 or not all(names) or len(set(names)) != len(names):
        return None
    body = [r for r in rows[1:] if len(r) == len(header)]
    if len(body) != len(rows) - 1:
        return None  # ragged rows: cells may sit under the wrong header
    if _is_data(header, body):
        return None
    return _Raw(caption, list(el.section), el.page, header, body)


def _typed(raw: _Raw) -> ExtractedTable:
    totals = [_is_total(r) for r in raw.rows]
    data = [r for r, t in zip(raw.rows, totals, strict=True) if not t]
    columns: list[TableColumn] = []
    converted: list[list[Cell]] = []
    for i, name in enumerate(raw.header):
        kind, unit = _column_type([r[i] for r in data])
        values = [_convert(r[i], kind) for r in raw.rows]
        shown = [v for v, t in zip(values, totals, strict=True) if v is not None and not t]
        distinct = list(dict.fromkeys(str(v) for v in shown))
        keep = _SAMPLES_ALL if len(distinct) <= _SAMPLES_ALL else _SAMPLES_SOME
        columns.append(
            TableColumn(
                key=f"c{i}",
                name=name,
                type=kind,
                unit=unit,
                distinct=len(distinct),
                # A cut value would match no row, so long ones are not offered.
                samples=[d for d in distinct if len(d) <= _SAMPLE_CHARS][:keep],
            )
        )
        converted.append(values)
    return ExtractedTable(
        caption=" ".join(raw.caption),
        section=raw.section,
        page=raw.page,
        columns=columns,
        rows=[list(r) for r in zip(*converted, strict=True)],
        totals=totals,
    )


def _is_total(row: Sequence[str]) -> bool:
    # FR-TSQ-05: counting a total row again would double every sum.
    first = next((c for c in row if not is_empty(c) and parse_number(c) is None), "")
    return bool(_TOTAL.match(first))


def _column_type(cells: Sequence[str]) -> tuple[ColumnType, str]:
    """FR-TSQ-04: one cell that does not parse makes the column text, never a silent gap."""
    filled = [c for c in cells if not is_empty(c)]
    if not filled:
        return ColumnType.TEXT, ""
    if not any(_LEADING_ZERO.match(c) for c in filled):  # 00123 is an identifier
        numbers = [parse_number(c) for c in filled]
        units = {n[1] for n in numbers if n is not None and n[1]}
        # 45% beside 0.3 is two scales in one column; a currency written once is not.
        mixed = "%" in units and any(n is not None and n[1] != "%" and n[0] for n in numbers)
        if all(n is not None for n in numbers) and len(units) <= 1 and not mixed:
            return ColumnType.NUMBER, next(iter(units), "")
    if all(parse_date(c) for c in filled):
        return ColumnType.DATE, ""
    return ColumnType.TEXT, ""


def _convert(cell: str, kind: ColumnType) -> Cell:
    if is_empty(cell):
        return None
    if kind == ColumnType.NUMBER:
        number = parse_number(cell)
        return number[0] if number else None
    if kind == ColumnType.DATE:
        return parse_date(cell)
    return cell
