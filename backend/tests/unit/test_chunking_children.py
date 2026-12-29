"""Spec 018: child chunks are small, complete, and tables keep their header."""

import uuid

import tiktoken

from app.modules.chunking.children import split_children
from app.modules.chunking.chunker import Chunk
from app.modules.chunking.indexer import CHUNKER_VERSION, PARENT_CHILD_VERSION
from tests.unit.auth_fakes import sync
from tests.unit.test_chunking_indexer import LONG, Env, T

ENC = tiktoken.get_encoding("cl100k_base")


def n(text: str) -> int:
    return len(ENC.encode(text))


def chunk(text: str, kind: str = "text") -> Chunk:
    return Chunk(text=text, section=("S",), page_start=2, page_end=3, kind=kind)  # type: ignore[arg-type]


def test_ac_tsq_07_text_children_fit_and_lose_nothing() -> None:
    text = "\n\n".join(f"Paragraph {i} about loans. It has two sentences." for i in range(60))
    out = split_children([chunk("short"), chunk(text)], ENC, 64)
    assert out[0] == (0, chunk("short"))
    children = [c for p, c in out if p == 1]
    assert len(children) > 3 and all(n(c.text) <= 64 for c in children)
    assert "".join(" ".join(c.text for c in children).split()) == "".join(text.split())
    assert {(c.section, c.page_start, c.page_end) for c in children} == {(("S",), 2, 3)}


def test_ac_tsq_07_table_children_repeat_the_header() -> None:
    header = "| Branch | Exposure |\n|---|---|"
    rows = "\n".join(f"| Branch {i} | {i * 10} |" for i in range(40))
    table = chunk(f"Table under: Register\n\n{header}\n{rows}", "table")
    children = [c for _, c in split_children([table], ENC, 80)]
    assert len(children) > 3
    assert all(header in c.text and n(c.text) <= 80 and c.kind == "table" for c in children)
    assert all(sum(f"| Branch {i} |" in c.text for c in children) == 1 for i in range(40))


def test_fr_tsq_13_a_header_too_wide_for_a_child_keeps_the_parent_whole() -> None:
    wide = "| " + " | ".join(f"Column number {i}" for i in range(30)) + " |"
    table = chunk(f"{wide}\n|{'---|' * 30}\n" + "\n".join([wide] * 5), "table")
    assert split_children([table], ENC, 64) == [(0, table)]


@sync
async def test_ac_tsq_07_index_stores_children_with_their_parent() -> None:
    env = Env()
    env.deps.child_tokens = 32
    doc = uuid.uuid4()
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    got = [p.payload for p in env.store.points.values()]
    assert all(n(p.text) <= 32 and p.parent_index is not None for p in got)
    assert all(p.parent_text is None or p.text in p.parent_text for p in got)
    assert len({p.parent_index for p in got}) < len(got)
    assert env.repo.rows[doc].chunker_version == PARENT_CHILD_VERSION

    # FR-TSQ-15: switching it off indexes the document again, as before the feature.
    env.deps.child_tokens = None
    assert await env.index(doc) == "indexed"
    assert env.repo.rows[doc].chunker_version == CHUNKER_VERSION
    assert {p.payload.parent_index for p in env.store.points.values()} >= {None}
