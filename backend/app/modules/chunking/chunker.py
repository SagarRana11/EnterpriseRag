"""Structure-aware recursive chunker (FR-CHK-03). Pure: no I/O, no settings.

Elements are grouped by section path; a chunk never crosses a section boundary, except that
small sections merge with their neighbours of the same parent while the total fits in
`max_tokens` (FR-CHK-13, FR-CHK-14): siblings merged together take their parent's path, so
a run of short cards or list items becomes one chunk under the heading above them. A figure
description of at least half of `max_tokens` is its own chunk (FR-CHK-15). Text is
split paragraph -> line -> sentence -> word -> tokens until each piece fits, then packed
greedily up to `max_tokens` with trailing pieces of up to `overlap` tokens repeated at the
start of the next chunk. Tables are kept whole when they fit, otherwise split by rows with
the header repeated in each part; tables never overlap. Each table part starts with its
context (D-0138): the section path and a short text just before the table (its caption or
lead-in), so its embedding says what the table is about. Overlap is chosen in whole pieces,
so a last piece longer than `overlap` means the next chunk starts without overlap.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from app.modules.ingestion.schemas import ParsedDocument, ParsedElement

# Separators tried in order; the regex keeps the separator attached to the preceding part.
_SPLITTERS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<=\n\n)"),
    re.compile(r"(?<=\n)"),
    re.compile(r"(?<=[.!?])\s+"),
    re.compile(r"(?<= )"),
)
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}")
# D-0138: a text this short right before a table is read as its caption or lead-in.
_CAPTION_MAX_TOKENS = 40


class Tokenizer(Protocol):
    def encode(self, text: str) -> list[int]: ...
    def decode(self, tokens: list[int]) -> str: ...


@dataclass(frozen=True)
class Chunk:
    text: str
    section: tuple[str, ...]
    page_start: int | None
    page_end: int | None
    kind: Literal["text", "table"]


@dataclass(frozen=True)
class _Piece:
    text: str
    page: int | None


def chunk_document(
    doc: ParsedDocument,
    tokenizer: Tokenizer,
    max_tokens: int,
    overlap: int,
    min_section_tokens: int = 0,
    breaks: frozenset[int] = frozenset(),
) -> list[Chunk]:
    """`breaks`: indices into `doc.elements` that start a new chunk (FR-CK2-09)."""
    if overlap >= max_tokens:
        raise ValueError("overlap must be smaller than max_tokens")
    count = _counter(tokenizer)
    starts = {id(doc.elements[i]) for i in breaks if 0 <= i < len(doc.elements)}
    chunks: list[Chunk] = []
    groups = _sections(doc.elements)
    if min_section_tokens > 0:
        groups = _merge_small(groups, count, min_section_tokens, max_tokens)
    for section, elements in groups:
        text_buf: list[ParsedElement] = []
        prev: ParsedElement | None = None
        for el in elements:
            # FR-CHK-15: a full diagram description stands alone, like a table.
            alone = min_section_tokens > 0 and count(el.text) >= max_tokens // 2
            if el.kind == "figure" and alone:
                chunks += _text_chunks(text_buf, section, tokenizer, count, max_tokens, overlap)
                text_buf = []
                chunks += _text_chunks([el], section, tokenizer, count, max_tokens, overlap)
            elif el.kind == "table":
                # D-0138: headings alone before a table are already in its context line.
                if any(e.kind != "heading" for e in text_buf):
                    chunks += _text_chunks(text_buf, section, tokenizer, count, max_tokens, overlap)
                text_buf = []
                context = _table_context(section, prev, count, max_tokens)
                chunks += _table_chunks(el, section, tokenizer, count, max_tokens, context)
            else:
                if id(el) in starts and text_buf:
                    chunks += _text_chunks(text_buf, section, tokenizer, count, max_tokens, overlap)
                    text_buf = []
                text_buf.append(el)
            prev = el
        chunks += _text_chunks(text_buf, section, tokenizer, count, max_tokens, overlap)
    return chunks


def _counter(tokenizer: Tokenizer) -> Callable[[str], int]:
    return lambda s: len(tokenizer.encode(s))


def _sections(
    elements: Iterable[ParsedElement],
) -> list[tuple[tuple[str, ...], list[ParsedElement]]]:
    groups: list[tuple[tuple[str, ...], list[ParsedElement]]] = []
    for el in elements:
        if not el.text.strip():
            continue
        key = tuple(el.section)
        if groups and groups[-1][0] == key:
            groups[-1][1].append(el)
        else:
            groups.append((key, [el]))
    return groups


def _merge_small(
    groups: list[tuple[tuple[str, ...], list[ParsedElement]]],
    count: Callable[[str], int],
    floor: int,
    cap: int,
) -> list[tuple[tuple[str, ...], list[ParsedElement]]]:
    """FR-CHK-13: a group under `floor` tokens absorbs the next section of the same parent.
    FR-CHK-14: a group made only of small sections also absorbs a following small section
    of the same parent, so a run of short siblings (cards, list items) stays together. The
    total never exceeds `cap`; the merged key is the longest shared path (the parent
    heading) when there is one."""
    out: list[_Group] = []
    for key, els in groups:
        size = sum(count(e.text) for e in els)
        if out:
            g = out[-1]
            related = key[: len(g.family)] == g.family and key != g.family
            absorbs = g.size < floor or (g.small_run and size < floor)
            if related and absorbs and g.size + size <= cap:
                shared = _shared(g.key, key)
                g.key, g.family = (shared, shared) if shared else (g.key, g.family)
                g.elements += els
                g.size += size
                g.small_run = g.small_run and size < floor
                continue
        out.append(_Group(key, list(els), size, key[:-1], size < floor))
    return [(g.key, g.elements) for g in out]


@dataclass
class _Group:
    key: tuple[str, ...]
    elements: list[ParsedElement]
    size: int
    family: tuple[str, ...]
    small_run: bool


def _shared(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


def _text_chunks(
    elements: Sequence[ParsedElement],
    section: tuple[str, ...],
    tokenizer: Tokenizer,
    count: Callable[[str], int],
    max_tokens: int,
    overlap: int,
) -> list[Chunk]:
    pieces: list[_Piece] = []
    for el in elements:
        parts = _split(el.text.strip(), tokenizer, count, max_tokens, 0)
        parts[-1] += "\n\n"  # element boundary
        pieces += [_Piece(p, el.page) for p in parts]
    return [_chunk(group, section, "text") for group in _pack(pieces, count, max_tokens, overlap)]


def _split(
    text: str, tokenizer: Tokenizer, count: Callable[[str], int], max_tokens: int, level: int
) -> list[str]:
    if count(text) <= max_tokens:
        return [text]
    if level == len(_SPLITTERS):
        return _token_windows(text, tokenizer, count, max_tokens)
    parts = [p for p in _SPLITTERS[level].split(text) if p]
    if len(parts) == 1:
        return _split(text, tokenizer, count, max_tokens, level + 1)
    if level == 2:
        # Sentence split drops the whitespace; restore one space so packing keeps words apart.
        parts = [p + " " for p in parts[:-1]] + parts[-1:]
    out: list[str] = []
    for p in parts:
        out += _split(p, tokenizer, count, max_tokens, level + 1)
    return out


def _token_windows(
    text: str, tokenizer: Tokenizer, count: Callable[[str], int], max_tokens: int
) -> list[str]:
    """Hard split by tokens. A window end that cuts a multi-byte character decodes to U+FFFD,
    so the end moves back until the window decodes cleanly and still fits."""
    tokens = tokenizer.encode(text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        j = min(i + max_tokens, len(tokens))
        while j > i + 1:
            piece = tokenizer.decode(tokens[i:j])
            if not piece.endswith("\ufffd") and count(piece) <= max_tokens:
                break
            j -= 1
        out.append(tokenizer.decode(tokens[i:j]))
        i = j
    return out


def _pack(
    pieces: list[_Piece], count: Callable[[str], int], max_tokens: int, overlap: int
) -> list[list[_Piece]]:
    groups: list[list[_Piece]] = []
    current: list[_Piece] = []
    fresh = 0  # pieces in `current` not carried over as overlap
    for piece in pieces:
        if current and count(_join(current + [piece])) > max_tokens:
            if fresh:
                groups.append(current)
            current = _tail(current, count, overlap)
            # Overlap plus the new piece may still be too long: drop overlap pieces first.
            while current and count(_join(current + [piece])) > max_tokens:
                current = current[1:]
            fresh = 0
        current.append(piece)
        fresh += 1
    if fresh:
        groups.append(current)
    return groups


def _tail(pieces: list[_Piece], count: Callable[[str], int], overlap: int) -> list[_Piece]:
    tail: list[_Piece] = []
    for piece in reversed(pieces):
        if count(_join([piece, *tail])) > overlap:
            break
        tail.insert(0, piece)
    return tail


def _join(pieces: Sequence[_Piece]) -> str:
    return "".join(p.text for p in pieces).strip()


def _chunk(
    pieces: Sequence[_Piece], section: tuple[str, ...], kind: Literal["text", "table"]
) -> Chunk:
    pages = [p.page for p in pieces if p.page is not None]
    return Chunk(
        text=_join(pieces),
        section=section,
        page_start=min(pages) if pages else None,
        page_end=max(pages) if pages else None,
        kind=kind,
    )


def _table_context(
    section: tuple[str, ...],
    prev: ParsedElement | None,
    count: Callable[[str], int],
    max_tokens: int,
) -> str:
    """D-0138: section path plus a short caption or lead-in; dropped when it would take more
    than a quarter of the chunk."""
    parts = [f"Table under: {' > '.join(section)}"] if section else []
    if prev is not None and prev.kind == "text":
        lead = prev.text.strip()
        if lead and count(lead) <= _CAPTION_MAX_TOKENS:
            parts.append(lead)
    context = "\n".join(parts)
    return context if count(context) <= max_tokens // 4 else ""


def _table_chunks(
    el: ParsedElement,
    section: tuple[str, ...],
    tokenizer: Tokenizer,
    count: Callable[[str], int],
    max_tokens: int,
    context: str = "",
) -> list[Chunk]:
    text = el.text.strip()
    prefix = context + "\n\n" if context else ""
    if count(prefix + text) <= max_tokens:
        return [_chunk([_Piece(prefix + text, el.page)], section, "table")]
    lines = text.split("\n")
    n_header = 2 if len(lines) > 1 and _TABLE_RULE.match(lines[1]) else 1
    header, rows = prefix + "\n".join(lines[:n_header]), lines[n_header:]
    room = max_tokens - count(header + "\n")
    if room <= 0:
        # Header alone does not fit: fall back to plain token windows.
        return [
            _chunk([_Piece(p, el.page)], section, "table")
            for p in _split(text, tokenizer, count, max_tokens, len(_SPLITTERS))
        ]
    chunks: list[Chunk] = []
    body: list[str] = []
    for row in rows:
        for part in _row_parts(row, header, tokenizer, count, room, max_tokens):
            if body and count(header + "\n" + "\n".join([*body, part])) > max_tokens:
                chunks.append(
                    _chunk([_Piece(header + "\n" + "\n".join(body), el.page)], section, "table")
                )
                body = []
            body.append(part)
    if body:
        chunks.append(_chunk([_Piece(header + "\n" + "\n".join(body), el.page)], section, "table"))
    return chunks


def _row_parts(
    row: str,
    header: str,
    tokenizer: Tokenizer,
    count: Callable[[str], int],
    room: int,
    max_tokens: int,
) -> list[str]:
    """Split a row so header + part fits; merges across the newline can change counts."""
    out: list[str] = []
    for part in _split(row, tokenizer, count, room, len(_SPLITTERS)):
        excess = count(header + "\n" + part) - max_tokens
        if excess > 0 and room - excess > 0:
            out += _split(part, tokenizer, count, room - excess, len(_SPLITTERS))
        else:
            out.append(part)
    return out
