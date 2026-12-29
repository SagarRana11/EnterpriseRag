"""FR-CHK-16, AC-CHK-12: the Admin chunk list returns the indexed version's real chunks."""

import uuid

import pytest
import tiktoken

from app.modules.chunking import service
from app.modules.chunking.indexer import IndexDeps, index_document
from app.modules.chunking.schemas import IndexStatus
from tests.unit.auth_fakes import sync
from tests.unit.chunking_fakes import FakeChunkRepo, FakeEmbedder, FakeReader, FakeSparse, FakeStore

T = uuid.uuid4()
LONG = " ".join(f"Sentence {i} about invoices and payment terms." for i in range(300))


def _deps() -> IndexDeps:
    return IndexDeps(
        repo=FakeChunkRepo(),
        reader=FakeReader(),
        embedder=FakeEmbedder(),
        sparse=FakeSparse(),
        store=FakeStore(),
        tokenizer=tiktoken.get_encoding("cl100k_base"),
        chunk_tokens=128,
        chunk_overlap=16,
        max_retries=3,
    )


@sync
async def test_ac_chk_12_lists_indexed_chunks_in_order() -> None:
    deps, doc = _deps(), uuid.uuid4()
    ap = deps.reader.put(T, doc, LONG)  # type: ignore[attr-defined]
    assert await index_document(deps, T, doc) == "indexed"

    out = await service.indexed_chunks(deps.repo, deps.store, deps.reader, T, doc)  # type: ignore[arg-type]

    assert out.index_status == IndexStatus.INDEXED
    assert (out.version_id, out.version) == (ap.version_id, 1)
    assert len(out.chunks) == deps.repo.rows[doc].chunk_count > 1  # type: ignore[attr-defined]
    assert [c.chunk_index for c in out.chunks] == list(range(len(out.chunks)))
    stored = {p.payload.chunk_index: p.payload.text for p in deps.store.points.values()}  # type: ignore[attr-defined]
    assert all(c.text == stored[c.chunk_index] and c.section == ["S"] for c in out.chunks)


@sync
async def test_ac_chk_12_not_indexed_yet_is_empty() -> None:
    deps, doc = _deps(), uuid.uuid4()
    deps.reader.put(T, doc, "x")  # type: ignore[attr-defined]

    out = await service.indexed_chunks(deps.repo, deps.store, deps.reader, T, doc)  # type: ignore[arg-type]

    assert out.chunks == [] and out.version_id is None and out.index_status is None


@sync
async def test_ac_chk_12_other_tenant_or_missing_document_is_not_found() -> None:
    deps, doc = _deps(), uuid.uuid4()
    deps.reader.put(T, doc, LONG)  # type: ignore[attr-defined]
    await index_document(deps, T, doc)

    with pytest.raises(service.DocumentNotFoundError):
        await service.indexed_chunks(deps.repo, deps.store, deps.reader, uuid.uuid4(), doc)  # type: ignore[arg-type]
