"""Child chunks (FR-TSQ-13). Pure. A parent is a chunk from `chunk_document`; its children are
small pieces of the same text, embedded and searched in its place. A table child repeats the
table's header, so a single row still says what its numbers are."""

from collections.abc import Callable, Sequence
from dataclasses import replace

from app.modules.chunking.chunker import (
    Chunk,
    Tokenizer,
    _counter,
    _pack,
    _Piece,
    _split,
    _table_chunks,
)
from app.modules.ingestion.schemas import ParsedElement


def split_children(
    parents: Sequence[Chunk], tokenizer: Tokenizer, child_tokens: int
) -> list[tuple[int, Chunk]]:
    """(parent index, child) pairs in reading order; a parent that already fits is its own
    only child."""
    count = _counter(tokenizer)
    out: list[tuple[int, Chunk]] = []
    for i, parent in enumerate(parents):
        if count(parent.text) <= child_tokens:
            out.append((i, parent))
        elif parent.kind == "table":
            out += [(i, c) for c in _table_children(parent, tokenizer, count, child_tokens)]
        else:
            pieces = [
                _Piece(p, None) for p in _split(parent.text, tokenizer, count, child_tokens, 0)
            ]
            for group in _pack(pieces, count, child_tokens, 0):
                text = "".join(p.text for p in group).strip()
                if text:
                    out.append((i, replace(parent, text=text)))
    return out


def _table_children(
    parent: Chunk, tokenizer: Tokenizer, count: Callable[[str], int], child_tokens: int
) -> list[Chunk]:
    lines = parent.text.split("\n")
    start = next((n for n, line in enumerate(lines) if line.lstrip().startswith("|")), None)
    if start is None:
        return [parent]
    context, table = "\n".join(lines[:start]).strip(), "\n".join(lines[start:])
    header = "\n".join(lines[start : start + 2])
    # The context line is dropped first: the parent's blurb already places the table.
    for kept in (context, ""):
        if count(f"{kept}\n\n{header}") <= child_tokens // 2:
            el = ParsedElement(kind="table", text=table, page=None, section=list(parent.section))
            children = _table_chunks(el, parent.section, tokenizer, count, child_tokens, kept)
            return [replace(parent, text=c.text) for c in children]
    return [parent]  # a header this wide leaves no room for rows
