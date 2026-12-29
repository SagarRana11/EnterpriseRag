"""Document parsing (FR-ING-09, C-ARCH-3). Docling for every FR-ING-07 format; scanned PDF
pages go through RapidOCR (D-0040). Output keeps page numbers and the section heading path of
each element, for citations in milestone 5."""

import asyncio
import io
import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Protocol

from app.core import tracing
from app.modules.ingestion.formula_images import formula_images, unread_formula
from app.modules.ingestion.formulas import fill_formulas
from app.modules.ingestion.ruled_tables import use_drawn_borders
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.ingestion.upright_pages import PageReader, turn_pages

log = logging.getLogger(__name__)


class ParseError(RuntimeError):
    """Parse failed; the pipeline retries (FR-ING-12)."""


class EncryptedDocumentError(ParseError):
    """Password-protected PDF: retrying cannot help, so the version fails at once (plan)."""


class DocumentParser(Protocol):
    async def parse(self, data: bytes, filename: str) -> ParsedDocument: ...


def _build_converter(figures: bool) -> Any:
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    # FR-FIG-01: keep picture images (scale 2 so small labels stay legible to the vision model).
    options = PdfPipelineOptions(
        do_ocr=True,
        ocr_options=RapidOcrOptions(),
        generate_picture_images=figures,
        images_scale=2.0 if figures else 1.0,
    )
    return DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )


def _png(image: Any) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _shares(doc: Any, item: Any) -> tuple[float, float] | None:
    """(area, width) of a picture as shares of its page; None when unknown (DOCX, PPTX have
    no page geometry)."""
    prov = getattr(item, "prov", None)
    if not prov:
        return None
    page = doc.pages.get(prov[0].page_no)
    if page is None or page.size is None or not page.size.width or not page.size.height:
        return None
    box, w, h = prov[0].bbox, float(page.size.width), float(page.size.height)
    return float(box.area()) / (w * h), float(box.r - box.l) / w


def _box(item: Any) -> tuple[int, float, float, float, float] | None:
    prov = getattr(item, "prov", None)
    if not prov:
        return None
    b = prov[0].bbox
    return prov[0].page_no, b.l, b.r, min(b.t, b.b), max(b.t, b.b)


def _inside(item: Any, boxes: list[tuple[int, float, float, float, float]]) -> bool:
    me = _box(item)
    if me is None:
        return False
    page, x = me[0], (me[1] + me[2]) / 2
    y = (me[3] + me[4]) / 2
    return any(p == page and x0 <= x <= x1 and lo <= y <= hi for p, x0, x1, lo, hi in boxes)


_GLYPH_MAX_CHARS = 2


@dataclass
class _Rec:
    """One reading-order item before section paths are assigned. `box` is (page, l, t, r, b)
    with the origin top-left, None without page geometry."""

    kind: str
    text: str
    page: int | None
    box: tuple[int, float, float, float, float] | None
    level: int = 1
    in_picture: bool = False
    image: Any = None
    grid: bool = False
    glyph: bool = False
    line_h: float | None = None  # FR-FIG-15: height of the title line, set when merged
    inner: str | None = None  # FR-FIG-18: text printed inside a chart or diagram
    chart: bool = False  # FR-FIG-19: mostly numeric labels
    formula: str | None = None  # FR-FIG-25: what text recognition read in a formula
    png: bytes | None = None  # FR-FIG-25: the formula cut out of its page
    ref: str = ""
    captions: tuple[str, ...] = ()  # FR-ING-22: refs of the captions of a table


_NUMBER = re.compile(r"^\d{1,2}\.?$")
_LABEL_MAX_WORDS = 6
# FR-FIG-15: a heading at least this many times the median heading height is a display
# (chapter) heading; Docling gives every section header level 1.
_DISPLAY_RATIO = 2.5
_ROW_TOLERANCE = 4.0
_ALIGN_TOLERANCE = 6.0
_PROSE_MIN_WORDS = 6
_DISPLAY_MIN_CHARS = 4
_CARD_MAX_WORDS = 40
_CHART_NUMERIC_SHARE = 0.3
_NUMERIC = re.compile(r"^[\d.,%+\-–\s]+[a-zA-Z%]{0,4}$")
_INNER_PREFIX = "Text printed in the figure: "
# FR-FIG-13: a subtitle sits just under its heading, in the same column.
_SUBTITLE_GAP = 30.0
# FR-FIG-15: a display heading is also near the tallest heading of its page, so numbered
# card titles drawn on two lines stay below the page title.
_PAGE_TOP_RATIO = 0.8


def _tl_box(doc: Any, item: Any) -> tuple[int, float, float, float, float] | None:
    prov = getattr(item, "prov", None)
    if not prov:
        return None
    page = doc.pages.get(prov[0].page_no)
    if page is None or page.size is None or not page.size.height:
        return None
    b = prov[0].bbox.to_top_left_origin(page_height=float(page.size.height))
    return prov[0].page_no, b.l, b.t, b.r, b.b


def _centre_in(
    box: tuple[int, float, float, float, float], area: tuple[int, float, float, float, float]
) -> bool:
    x, y = (box[1] + box[3]) / 2, (box[2] + box[4]) / 2
    return box[0] == area[0] and area[1] <= x <= area[3] and area[2] <= y <= area[4]


def _display_text(text: str) -> bool:
    # A stray glyph ("T") drawn large is not a title.
    return _label_like(text) and len(text) >= _DISPLAY_MIN_CHARS


def _prose(text: str) -> bool:
    return len(text.split()) >= _PROSE_MIN_WORDS and text.rstrip().endswith(".")


def _is_heading(item: Any) -> bool:
    from docling_core.types.doc.items.text import SectionHeaderItem, TitleItem

    return isinstance(item, TitleItem | SectionHeaderItem)


def _label_like(text: str) -> bool:
    words = text.split()
    has_letter = any(c.isalpha() for c in text)
    return (
        has_letter
        and 0 < len(words) <= _LABEL_MAX_WORDS
        and not text.rstrip().endswith((".", ":", ";"))
    )


def _title_aligned(
    num: tuple[int, float, float, float, float] | None,
    label: tuple[int, float, float, float, float] | None,
) -> bool:
    """FR-FIG-14: a card number sits left-aligned just above its label, or just left of it
    on the same line; chart axis ticks next to an axis title do neither."""
    if num is None or label is None:
        return True
    height = num[4] - num[2]
    stacked = abs(num[1] - label[1]) <= _ALIGN_TOLERANCE and 0 <= label[2] - num[4] <= height
    inline = num[2] < label[4] and label[2] < num[4] and 0 <= label[1] - num[3] <= 2 * height
    return stacked or inline


def _merge_numbers(recs: list[_Rec]) -> list[_Rec]:
    """FR-FIG-14: a bare number ("01") followed on the same page by a short label is one
    heading ("01 Commuter"); layout models split numbered card and section titles."""
    out: list[_Rec] = []
    i = 0
    while i < len(recs):
        r = recs[i]
        nxt = recs[i + 1] if i + 1 < len(recs) else None
        if (
            r.kind in ("text", "heading")
            and _NUMBER.match(r.text)
            and nxt is not None
            and nxt.kind in ("text", "heading")
            and nxt.page == r.page
            and _label_like(nxt.text)
            and _title_aligned(r.box, nxt.box)
        ):
            box = r.box
            if r.box and nxt.box:
                box = (
                    r.box[0],
                    min(r.box[1], nxt.box[1]),
                    min(r.box[2], nxt.box[2]),
                    max(r.box[3], nxt.box[3]),
                    max(r.box[4], nxt.box[4]),
                )
            level = nxt.level if nxt.kind == "heading" else r.level
            line_h = nxt.box[4] - nxt.box[2] if nxt.box else None
            out.append(
                _Rec(
                    "heading",
                    f"{r.text} {nxt.text}",
                    r.page,
                    box,
                    level,
                    r.in_picture or nxt.in_picture,
                    line_h=line_h,
                )
            )
            i += 2
            continue
        out.append(r)
        i += 1
    return out


def _subtitles_after_headings(recs: list[_Rec]) -> list[_Rec]:
    """FR-FIG-13: text inside a picture (a title banner) is read before the heading drawn
    above it; put it back after the heading so it stays in that heading's section."""
    out = list(recs)
    for i in range(len(out) - 1):
        a, b = out[i], out[i + 1]
        if (
            a.kind == "text"
            and a.in_picture
            and b.kind == "heading"
            and a.box
            and b.box
            and a.box[0] == b.box[0]
            and b.box[1] < a.box[3]
            and a.box[1] < b.box[3]
            and b.box[2] < a.box[2]
            and a.box[2] - b.box[4] <= _SUBTITLE_GAP
        ):
            out[i], out[i + 1] = b, a
    return out


def _page_subtitles(recs: list[_Rec]) -> list[_Rec]:
    """FR-FIG-13: a text drawn inside a display heading's band (from its top to just under
    it, starting within its width) is that page's subtitle, wherever Docling read it; move
    it right after the heading."""
    out = list(recs)
    for h in recs:
        hb = h.box
        if h.kind != "heading" or h.level != 0 or hb is None:
            continue
        subs = [
            r
            for r in out
            if r.kind == "text"
            and r.box
            and r.box[0] == hb[0]
            and hb[1] <= r.box[1] <= hb[3]
            and hb[2] <= r.box[2] <= hb[4] + _SUBTITLE_GAP
        ]
        for r in subs:
            out.remove(r)
        i = out.index(h) + 1
        out[i:i] = subs
    return out


# FR-ING-23: the line printed under a signature. The name above it looks like a title.
_SIGNATURE_LINE = re.compile(
    r"^(signature( of\b|$)|signed by\b|authori[sz]ed signatory\b)", re.IGNORECASE
)
# Words of a real heading above a signature line ("Employee Declaration").
_FORM_TITLE = re.compile(
    r"\b(sign|approv|declar|acknowledg|accept|consent|undertak)", re.IGNORECASE
)
_NAME_WORDS = range(2, 5)


def _person_like(text: str) -> bool:
    words = text.split()
    return (
        len(words) in _NAME_WORDS
        and all(w[0].isupper() for w in words)
        and not any(c.isdigit() for c in text)
        and not _FORM_TITLE.search(text)
    )


def _signatures_to_text(recs: list[_Rec]) -> None:
    """FR-ING-23: a name just above a signature line is a signature, not a heading."""
    for r, below in zip(recs, recs[1:], strict=False):
        if (
            r.kind == "heading"
            and below.kind == "text"
            and _person_like(r.text)
            and _label_like(below.text)
            and _SIGNATURE_LINE.match(below.text.strip())
            and r.box is not None
            and below.box is not None
            and r.box[0] == below.box[0]
            and 0 <= below.box[2] - r.box[2]
            and below.box[2] - r.box[4] <= _SUBTITLE_GAP
        ):
            r.kind = "text"


def _assign_levels(recs: list[_Rec]) -> None:
    """FR-FIG-15: display headings become level 0. FR-FIG-16: short headings sharing a row
    with another heading on the page (cards, columns of a grid) are one level below the
    heading before them, so they group under it."""
    heads = [r for r in recs if r.kind == "heading" and r.box and r.level > 0]

    def height(r: _Rec) -> float:
        return r.line_h if r.line_h is not None else (r.box[4] - r.box[2] if r.box else 0.0)

    heights = sorted(height(r) for r in heads)
    tallest: dict[int | None, float] = {}
    for r in heads:
        tallest[r.page] = max(tallest.get(r.page, 0.0), height(r))
    if len(heights) >= 3:
        median = heights[len(heights) // 2]
        for r in heads:
            h = height(r)
            if (
                median > 0
                and h >= _DISPLAY_RATIO * median
                and h >= _PAGE_TOP_RATIO * tallest[r.page]
            ):
                r.level = 0
        # FR-FIG-15: a short text drawn as tall as a display heading is one (Docling
        # sometimes labels a page title as text).
        display = [height(r) for r in heads if r.level == 0]
        floor = _PAGE_TOP_RATIO * min(display) if display else 0.0
        for r in recs:
            if r.kind == "text" and r.box and display and _display_text(r.text):
                if height(r) >= floor and height(r) >= _DISPLAY_RATIO * median:
                    r.kind, r.level = "heading", 0
    # FR-FIG-16: grid cells (cards) have short bodies; article columns do not.
    body: dict[int, int] = {}
    last: _Rec | None = None
    for r in recs:
        if r.kind == "heading":
            last = r
            body[id(r)] = 0
        elif last is not None and r.kind == "text":
            body[id(last)] += len(r.text.split())
    rows = [
        r
        for r in heads
        if r.level > 0 and _label_like(r.text) and body.get(id(r), 0) <= _CARD_MAX_WORDS
    ]
    for r in rows:
        me = r.box
        r.grid = me is not None and any(
            o is not r
            and o.box is not None
            and o.box[0] == me[0]
            and abs(o.box[2] - me[2]) <= _ROW_TOLERANCE
            and (o.box[3] <= me[1] or me[3] <= o.box[1])
            for o in rows
        )
    # A short heading between two grid headings of its page is a grid cell whose row
    # partner was not found (reading order goes down one column, then the next).
    seq = [r for r in recs if r.kind == "heading"]
    for i in range(1, len(seq) - 1):
        r, p, n = seq[i], seq[i - 1], seq[i + 1]
        if not r.grid and r.level > 0 and _label_like(r.text) and p.grid and n.grid:
            r.grid = r.page == p.page == n.page
    # A grid heading's parent is the last other heading drawn above it (reading order may
    # visit a heading below the grid between two of its columns).
    parents: list[_Rec] = []
    for r in recs:
        if r.kind != "heading":
            continue
        if not r.grid:
            parents.append(r)
            continue
        above = [p for p in parents if _above(p, r)]
        r.level = (above or parents or [_Rec("heading", "", None, None, 0)])[-1].level + 1


# FR-ING-21: "3.1" belongs to "3"; a larger jump ("2.75 Lakh" after "2.1") is no heading number.
_OUTLINE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)\.?\s+\S")
_OUTLINE_MAX_GAP = 3
_CHAPTER = re.compile(r"^[1-9]\d?\.\s+\S")


def _outline_number(text: str) -> tuple[int, ...] | None:
    m = _OUTLINE.match(text)
    return tuple(int(n) for n in m.group(1).split(".")) if m else None


def _captions_before_tables(recs: list[_Rec]) -> list[_Rec]:
    """FR-ING-22: a caption read after its table goes just before it. Only one drawn above the
    table moves: one drawn below may belong to the next table."""
    out = list(recs)
    for t in recs:
        for ref in t.captions:
            c = next((r for r in out if r.ref == ref), None)
            if c is None or c.kind != "text" or c.box is None or t.box is None:
                continue
            if c.box[0] != t.box[0] or c.box[4] > t.box[2] + _ROW_TOLERANCE:
                continue
            if out.index(c) > out.index(t):
                out.remove(c)
                out.insert(out.index(t), c)
    return out


def _section_paths(recs: list[_Rec], keep: set[int]) -> list[list[str]]:
    """FR-ING-21: section path per record; "3.1" goes under the "3" before it. Without a clear
    parent a heading keeps its place by level. `keep`: headings `restructure` never demotes."""
    path: list[tuple[int, str]] = []
    open_: dict[tuple[int, ...], tuple[list[tuple[int, str]], int]] = {}
    chapter: tuple[int, int, list[tuple[int, str]]] | None = None  # number, level, path above
    out: list[list[str]] = []
    for i, r in enumerate(recs):
        if r.kind == "heading":
            level = r.level
            num = _outline_number(r.text)
            if level < 0 or (level == 0 and num is None):
                open_, chapter = {}, None
            above = None
            parent = open_.get(num[:-1]) if num and len(num) > 1 else None
            if num and parent and 0 < num[-1] - parent[1] <= _OUTLINE_MAX_GAP:
                open_[num[:-1]] = (parent[0], num[-1])
                if level <= parent[0][-1][0]:
                    level, above = parent[0][-1][0], parent[0]
            # FR-ING-21: a tall chapter title (FR-FIG-15) stays a sibling of the chapter before.
            single = r.box is not None and not r.grid and bool(_CHAPTER.match(r.text))
            follows = num and single and chapter and 0 < num[0] - chapter[0] <= _OUTLINE_MAX_GAP
            if follows and chapter and {level, chapter[1]} == {0, 1}:
                level, above = chapter[1], chapter[2]
            path = (
                [*above, (level, r.text)]
                if above is not None
                else [p for p in path if p[0] < level] + [(level, r.text)]
            )
            if num:
                open_ = {k: v for k, v in open_.items() if k[: len(num)] != num}
                # FR-FIG-09: `restructure` demotes these, so they hold no sections.
                nxt = recs[i + 1] if i + 1 < len(recs) else None
                figure = nxt is not None and nxt.kind == "figure" and nxt.formula is None
                if i in keep or not (figure or _sentence_like(r.text)):
                    open_[num] = (path, 0)
                    if single:
                        chapter = (num[0], level, path[:-1])
        out.append([h for _, h in path])
    return out


def _above(p: _Rec, r: _Rec) -> bool:
    if p.page is None or r.page is None or p.page != r.page:
        return (p.page or 0) <= (r.page or 0)
    return p.box is None or r.box is None or p.box[2] < r.box[2]


def to_parsed(
    doc: Any,
    figures: bool = False,
    min_area: float = 0.0,
    context_words: int = 0,
    min_width: float = 0.0,
    formulas: dict[str, bytes] | None = None,
) -> ParsedDocument:
    """Flatten a DoclingDocument into reading-order elements with their section path. With
    `figures`, each picture of at least `min_area` of its page, or `min_width` of its width,
    becomes a `figure` element carrying its PNG and empty text, for the describe step
    (FR-FIG-01, FR-FIG-02, FR-FIG-11). Text Docling nests inside a picture is kept
    (FR-FIG-13). A formula without text becomes a `figure` whatever its size, with its PNG from
    `formulas` (by self_ref); without a PNG it is still counted (FR-FIG-25)."""
    from docling_core.types.doc.items.picture.picture import PictureItem
    from docling_core.types.doc.items.table.table import TableItem
    from docling_core.types.doc.items.text import SectionHeaderItem, TitleItem

    def keep(item: Any) -> bool:
        # FR-FIG-02, FR-FIG-11: logos are small both ways; flow strips and banners are wide.
        shares = _shares(doc, item)
        if shares is None:
            return True
        return shares[0] >= min_area or (min_width > 0 and shares[1] >= min_width)

    items = list(doc.iterate_items(traverse_pictures=True))
    sheet_of = _sheets(doc)
    owner: dict[str, str] = {}
    for p in getattr(doc, "pictures", []):
        for c in p.children:
            owner[c.cref] = p.self_ref
    head_boxes = [
        (getattr(i, "self_ref", ""), b)
        for i, _ in items
        if isinstance(i, TitleItem | SectionHeaderItem) and (b := _tl_box(doc, i))
    ]
    images: dict[int, Any] = {}
    boxes: list[tuple[int, float, float, float, float]] = []
    for i, _ in items if figures else ():
        if not isinstance(i, PictureItem) or not keep(i):
            continue
        pbox = _tl_box(doc, i)
        # FR-FIG-13: a picture drawn behind a heading that is not its own text is a
        # background (title banner), not a figure.
        if pbox and any(
            owner.get(ref) != i.self_ref and _centre_in(hb, pbox) for ref, hb in head_boxes
        ):
            continue
        if (img := i.get_image(doc)) is not None:
            images[id(i)] = img
    # FR-FIG-18: a picture holding prose (a card, a text box) is a layout container: its text
    # is the content and it is not described. Any other kept picture is a chart or diagram:
    # its labels go to the vision model as context instead of into the body text.
    hidden: set[str] = set()
    inner: dict[int, str] = {}
    charts: set[int] = set()
    for i, _ in items:
        if id(i) not in images:
            continue
        kids = [c.resolve(doc) for c in i.children]
        texts = [(getattr(k, "text", "") or "").strip() for k in kids]
        if any(_prose(t) for k, t in zip(kids, texts, strict=True) if not _is_heading(k)):
            del images[id(i)]
            continue
        hidden |= {k.self_ref for k in kids if not _is_heading(k)}
        if labels := [t for t in texts if t]:
            inner[id(i)] = " | ".join(labels)
            numeric = sum(1 for t in labels if _NUMERIC.match(t))
            if numeric >= _CHART_NUMERIC_SHARE * len(labels):
                charts.add(id(i))
        if box := _box(i):
            boxes.append(box)

    recs: list[_Rec] = []
    pending: _Rec | None = None  # figure waiting for its leading child headings
    pending_ref = ""
    after_number = False
    sheet: str | None = None
    for item, _ in items:
        ref = getattr(item, "self_ref", "")
        if ref in hidden:
            continue
        if (name := sheet_of.get(ref)) is not None and name != sheet:
            # D-0138: a workbook sheet is the outermost section of everything on it.
            sheet = name
            recs.append(_Rec("heading", f"Sheet: {name}", _page_box(doc, item)[0], None, -1))
        in_pic = ref in owner
        text_now = (getattr(item, "text", "") or "").strip()
        title_part = (
            isinstance(item, TitleItem | SectionHeaderItem)
            or bool(_NUMBER.match(text_now))
            or (after_number and _label_like(text_now))
        )
        if pending is not None and (owner.get(ref) != pending_ref or not title_part):
            recs.append(pending)
            pending = None
        after_number = bool(_NUMBER.match(text_now))
        if isinstance(item, PictureItem):
            image = images.get(id(item))
            if image is not None:
                # FR-FIG-16: a card's title headings come before its picture, so the
                # figure lands in the card's section, not the one before it.
                pending = _Rec(
                    "figure",
                    "",
                    *_page_box(doc, item),
                    image=image,
                    inner=inner.get(id(item)),
                    chart=id(item) in charts,
                )
                pending_ref = ref
            continue
        if figures and unread_formula(item):
            page, box = _page_box(doc, item)
            ocr = (item.orig or "").strip()
            recs.append(_Rec("figure", "", page, box, formula=ocr, png=(formulas or {}).get(ref)))
            continue
        if isinstance(item, TableItem):
            text = _table_body(item.export_to_markdown(doc=doc))
        else:
            text = (getattr(item, "text", "") or "").strip()
        if not text:
            continue
        # FR-FIG-12: arrow glyphs inside a described picture read as stray text ("7"); they
        # are dropped after FR-FIG-14 had the chance to use a number as a card title.
        plain = not isinstance(item, TableItem | TitleItem | SectionHeaderItem)
        glyph = plain and len(text) <= _GLYPH_MAX_CHARS and _inside(item, boxes)
        page, box = _page_box(doc, item)
        if isinstance(item, TitleItem | SectionHeaderItem):
            level = 0 if isinstance(item, TitleItem) else item.level
            recs.append(_Rec("heading", text, page, box, level, in_pic))
        else:
            kind = "table" if isinstance(item, TableItem) else "text"
            linked = tuple(c.cref for c in getattr(item, "captions", ()))
            recs.append(
                _Rec(
                    kind,
                    text,
                    page,
                    box,
                    in_picture=in_pic,
                    glyph=glyph,
                    ref=ref,
                    captions=linked if kind == "table" else (),
                )
            )
    if pending is not None:
        recs.append(pending)

    recs = [r for r in _merge_numbers(recs) if not r.glyph]
    recs = _subtitles_after_headings(recs)
    _signatures_to_text(recs)
    _assign_levels(recs)
    recs = _captions_before_tables(_page_subtitles(recs))
    # FR-FIG-15: a display heading is a chapter title, never a figure caption.
    # FR-FIG-16: a picture's own title text is not a caption of that picture.
    titles = {
        i for i, r in enumerate(recs) if r.kind == "heading" and (r.level <= 0 or r.in_picture)
    }
    elements: list[ParsedElement] = []
    for r, section in zip(recs, _section_paths(recs, titles), strict=True):
        elements.append(
            ParsedElement(
                kind=r.kind,  # type: ignore[arg-type]
                text=r.text,
                page=r.page,
                section=section,
                image_png=_png(r.image) if r.image is not None else r.png,
                context=f"{_INNER_PREFIX}{r.inner}" if r.inner else None,
                chart=r.chart,
                formula=r.formula,
            )
        )
    return ParsedDocument(
        page_count=len(doc.pages), elements=restructure(elements, context_words, titles)
    )


def _table_body(markdown: str) -> str:
    """D-0138: Docling prints a table's caption above its markdown; the caption is also its own
    text element just before the table, so it is dropped here and the first line of the table
    stays the header the chunker repeats."""
    lines = markdown.strip().split("\n")
    start = next((i for i, line in enumerate(lines) if line.lstrip().startswith("|")), 0)
    return "\n".join(lines[start:])


def _sheets(doc: Any) -> dict[str, str]:
    """D-0138: self_ref of every item on a workbook sheet -> the sheet's name. Docling keeps
    the name only on the sheet's group, which `iterate_items` does not yield."""
    from docling_core.types.doc.labels import GroupLabel

    out: dict[str, str] = {}
    for group in getattr(doc, "groups", []):
        if group.label != GroupLabel.SHEET or not group.name:
            continue
        for item, _ in doc.iterate_items(root=group, traverse_pictures=True):
            out.setdefault(item.self_ref, group.name)
    return out


def _page_box(
    doc: Any, item: Any
) -> tuple[int | None, tuple[int, float, float, float, float] | None]:
    prov = getattr(item, "prov", None)
    return (prov[0].page_no if prov else None), _tl_box(doc, item)


_SENTENCE_MARK = re.compile(r"[;!]")
_MAX_HEADING_WORDS = 12


def _sentence_like(text: str) -> bool:
    # FR-FIG-09: layout models label bold sentences as headings; real headings are short.
    return len(text.split()) > _MAX_HEADING_WORDS or bool(_SENTENCE_MARK.search(text))


def _remap(section: list[str], remaps: list[tuple[list[str], list[str]]]) -> list[str]:
    for old, new in sorted(remaps, key=lambda r: -len(r[0])):
        if section[: len(old)] == old:
            section = new + section[len(old) :]
    return section


def _context(elements: list[ParsedElement], i: int, words: int) -> str | None:
    def side(items: list[ParsedElement], from_end: bool) -> list[str]:
        got: list[str] = []
        for e in items:
            if e.kind == "figure":
                continue
            w = e.text.split()
            got = w + got if from_end else got + w
            if len(got) >= words:
                break
        return got[-words:] if from_end else got[:words]

    before = " ".join(side(elements[:i][::-1], True))
    after = " ".join(side(elements[i + 1 :], False))
    joined = "\n...\n".join(p for p in (before, after) if p)
    return joined or None


def _figure_context(elements: list[ParsedElement], i: int, words: int) -> str | None:
    caption = elements[i].caption
    parts = [f"Figure title: {caption}"] if caption else []
    if elements[i].context:  # FR-FIG-18: labels printed in the figure
        parts.append(elements[i].context or "")
    if near := _context(elements, i, words):
        parts.append(near)
    return "\n".join(parts) or None


def restructure(
    elements: list[ParsedElement], context_words: int, keep: set[int] | None = None
) -> list[ParsedElement]:
    """Fix layout mislabels around figures (FR-FIG-09, FR-FIG-10): a heading right before a
    figure becomes its caption, a sentence-like heading becomes text, and either way its
    subtree continues the section in effect before it. Figures get nearby text as context."""
    out: list[ParsedElement] = []
    remaps: list[tuple[list[str], list[str]]] = []
    caption: str | None = None
    for i, e in enumerate(elements):
        # A remap covers only the demoted heading's subtree; a heading at its level ends it.
        ends = e.kind == "heading"
        remaps = [
            r
            for r in remaps
            if e.section[: len(r[0])] == r[0] and not (ends and len(e.section) <= len(r[0]))
        ]
        kind = e.kind
        if kind == "heading" and i not in (keep or set()):
            # FR-FIG-25: the heading above a formula is its section, not its caption.
            nxt = elements[i + 1] if i + 1 < len(elements) else None
            is_caption = nxt is not None and nxt.kind == "figure" and nxt.formula is None
            if is_caption or _sentence_like(e.text):
                # Not a real heading: the section in effect before it continues.
                before = out[-1].section if out else list(e.section[:-1])
                remaps.append((list(e.section), list(before)))
                if is_caption:
                    caption = e.text
                    continue
                kind = "text"
        update: dict[str, Any] = {"kind": kind, "section": _remap(list(e.section), remaps)}
        if kind == "figure":
            update["caption"], caption = caption, None
        out.append(e.model_copy(update=update))
    if context_words > 0:
        out = [
            e.model_copy(update={"context": _figure_context(out, i, context_words)})
            if e.kind == "figure" and e.formula is None
            else e
            for i, e in enumerate(out)
        ]
    return out


def _bbox(b: Any) -> list[float] | None:
    return None if b is None else [round(float(v), 1) for v in (b.l, b.t, b.r, b.b)]


def _page_observations(page: Any) -> dict[str, Any]:
    """FR-TRC-04: what Docling's layout model and OCR saw on one PDF page."""
    out: dict[str, Any] = {"page": page.page_no}
    layout = getattr(getattr(page, "predictions", None), "layout", None)
    out["layout_clusters"] = [
        {
            "label": str(getattr(c.label, "value", c.label)),
            "confidence": round(float(c.confidence), 3),
            "bbox": _bbox(c.bbox),
        }
        for c in (getattr(layout, "clusters", None) or [])
    ]
    cells = getattr(getattr(page, "parsed_page", None), "textline_cells", None) or []
    ocr = [c for c in cells if getattr(c, "from_ocr", False)]
    out["text_cells"] = len(cells)
    out["ocr_cells"] = [{"text": c.text, "confidence": round(float(c.confidence), 3)} for c in ocr]
    return out


def observe_conversion(result: Any, min_area: float, min_width: float) -> dict[str, Any]:
    """FR-TRC-04: Docling's observations for the trace; only built with content tracing on."""
    doc = result.document
    items = []
    for item, level in doc.iterate_items(traverse_pictures=True):
        prov = getattr(item, "prov", None) or []
        items.append(
            {
                "ref": getattr(item, "self_ref", ""),
                "label": str(getattr(item.label, "value", item.label)),
                "level": level,
                "page": prov[0].page_no if prov else None,
                "bbox": _bbox(prov[0].bbox) if prov else None,
                "text": getattr(item, "text", None),
            }
        )
    pictures = []
    for p in getattr(doc, "pictures", []):
        shares = _shares(doc, p)
        kept = shares is None or shares[0] >= min_area or (min_width > 0 and shares[1] >= min_width)
        img = p.get_image(doc) if hasattr(p, "get_image") else None
        pictures.append(
            {
                "ref": p.self_ref,
                "page": p.prov[0].page_no if p.prov else None,
                "area_share": round(shares[0], 4) if shares else None,
                "width_share": round(shares[1], 4) if shares else None,
                "kept": kept,
                "crop": tracing.image(_png(img)) if img is not None else None,
            }
        )
    conf: Any = getattr(result, "confidence", None)
    return {
        "status": str(getattr(result.status, "value", result.status)),
        "confidence": conf.model_dump(mode="json") if hasattr(conf, "model_dump") else None,
        "timings": {
            k: round(float(getattr(v, "times", [0])[0] if getattr(v, "times", None) else 0), 3)
            for k, v in (getattr(result, "timings", None) or {}).items()
        },
        "pages": [_page_observations(pg) for pg in (getattr(result, "pages", None) or [])],
        "items": items,
        "pictures": pictures,
    }


def _element_view(e: ParsedElement) -> dict[str, Any]:
    return {
        "kind": e.kind,
        "page": e.page,
        "section": e.section,
        "text": e.text,
        "caption": e.caption,
        "context": e.context,
    }


def _with_formula_values(data: bytes) -> bytes:
    """FR-TSQ-07. A workbook openpyxl cannot read goes to Docling as it is, which reports it."""
    try:
        return fill_formulas(data)
    except Exception as exc:  # noqa: BLE001
        log.warning("formula_fill_skipped", extra={"error": type(exc).__name__})
        return data


def _read_drawn_borders(doc: Any, data: bytes) -> None:
    """D-0201. A failure here leaves Docling's tables as they are."""
    try:
        replaced = use_drawn_borders(doc, data)
    except Exception as exc:  # noqa: BLE001
        log.warning("ruled_tables_skipped", extra={"error": type(exc).__name__})
        return
    if replaced:
        log.info("ruled_tables_used", extra={"tables": replaced})


def _formula_images(doc: Any, data: bytes) -> dict[str, bytes]:
    """FR-FIG-25. A failure here leaves the formulas unread; the picture check reports them."""
    try:
        return formula_images(doc, data)
    except Exception as exc:  # noqa: BLE001
        log.warning("formula_images_skipped", extra={"error": type(exc).__name__})
        return {}


def _without_layout_tables(data: bytes) -> bytes:
    """TD-0085: Docling drops the text of tables that only lay out a page. A table that holds
    another table is one of those; its cells become blocks, the inner data tables stay."""
    from bs4 import BeautifulSoup

    if data.lower().count(b"<table") < 2:
        return data
    soup = BeautifulSoup(data, "lxml")
    layout = [t for t in soup.find_all("table") if t.find("table") is not None]
    if not layout:
        return data
    # Collected first: renaming a table changes which table its parts belong to.
    parts = [
        part
        for part in soup.find_all(["thead", "tbody", "tfoot", "tr", "td", "th", "caption"])
        if any(part.find_parent("table") is t for t in layout)
    ]
    for tag in [*layout, *parts]:
        tag.name = "div"
    return soup.encode("utf-8")


class DoclingParser:
    """Converter (models) loads once per process on first use; conversion runs in a thread so
    the worker event loop stays free."""

    def __init__(
        self,
        figures: bool = False,
        min_area: float = 0.0,
        context_words: int = 0,
        min_width: float = 0.0,
    ) -> None:
        self._min_width = min_width
        self._figures = figures
        self._context_words = context_words
        self._min_area = min_area
        self._converter: Any = None
        self._page_reader: PageReader | None = None
        self._lock = threading.Lock()
        # Docling does not document `convert` as safe for concurrent calls on one converter.
        self._convert_lock = threading.Lock()

    def _get(self) -> Any:
        with self._lock:
            if self._converter is None:
                self._converter = _build_converter(self._figures)
            return self._converter

    def _with_upright_pages(self, data: bytes) -> bytes:
        """FR-ING-24. A failure here leaves the pages as they are."""

        def reader() -> PageReader:
            # Most PDFs have no scans, so the models load on the first one.
            if self._page_reader is None:
                self._page_reader = PageReader()
            return self._page_reader

        try:
            with self._convert_lock:
                data, turned = turn_pages(
                    data,
                    lambda image: reader().find_lines(image),
                    lambda image: reader().read_score(image),
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("upright_pages_skipped", extra={"error": type(exc).__name__})
            return data
        if turned:
            log.info("sideways_pages_turned", extra={"pages": turned})
        return data

    def _parse_sync(self, data: bytes, filename: str) -> ParsedDocument:
        from docling.datamodel.base_models import ConversionStatus, DocumentStream

        converter = self._get()
        formulas: dict[str, bytes] = {}
        if filename.lower().endswith(".xlsx"):
            data = _with_formula_values(data)
        elif filename.lower().endswith((".html", ".htm")):
            data = _without_layout_tables(data)
        elif data.startswith(b"%PDF"):
            data = self._with_upright_pages(data)
        try:
            with (
                tracing.step(
                    "docling.convert", input={"filename": filename, "bytes": len(data)}
                ) as span,
                self._convert_lock,
            ):
                result = converter.convert(
                    DocumentStream(name=filename, stream=io.BytesIO(data)), raises_on_error=True
                )
                span.record(
                    output=lambda: observe_conversion(result, self._min_area, self._min_width)
                )
        except Exception as exc:
            # Heuristic: the /Encrypt key sits in the trailer at the end of the file.
            if data.startswith(b"%PDF") and b"/Encrypt" in data[-4096:]:
                raise EncryptedDocumentError("document is password-protected") from exc
            raise ParseError(f"parse failed: {type(exc).__name__}") from exc
        if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
            raise ParseError(f"parse status {result.status.value}")
        if data.startswith(b"%PDF"):
            _read_drawn_borders(result.document, data)
            if self._figures:
                formulas = _formula_images(result.document, data)
        with tracing.step("docling.structure") as span:
            span.record(
                input=lambda: {
                    "filename": filename,
                    "figures": self._figures,
                    "min_area": self._min_area,
                    "min_width": self._min_width,
                    "context_words": self._context_words,
                }
            )
            parsed = to_parsed(
                result.document,
                self._figures,
                self._min_area,
                self._context_words,
                self._min_width,
                formulas,
            )
            span.record(output=lambda: [_element_view(e) for e in parsed.elements])
        return parsed

    async def parse(self, data: bytes, filename: str) -> ParsedDocument:
        return await asyncio.to_thread(self._parse_sync, data, filename)
