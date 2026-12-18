"""FR-RET-03/06, BR-RET-01, AC-RET-01, AC-RET-02: `QdrantIndexSearch` against real Qdrant and
FastEmbed bm25. Throwaway 4-dim collection; dense vectors are fixed so the dense leg is
predictable without an embedding model."""

import asyncio
import uuid
from collections.abc import Iterator

import pytest

from app.core.ai.sparse import FastEmbedBm25
from app.core.config import load_settings
from app.modules.access.schemas import Classification, ScopeEntry
from app.modules.chunking.schemas import ChunkPayload
from app.modules.chunking.service import QdrantIndexSearch
from app.modules.chunking.vectorstore import Point, QdrantStore
from app.modules.retrieval.schemas import IndexHit, SearchFilters

pytestmark = pytest.mark.integration

T1, T2 = uuid.uuid4(), uuid.uuid4()
DEPT = ScopeEntry(department_id=uuid.uuid4(), classifications=tuple(Classification))
DOC_KEYWORD, DOC_MEANING, DOC_DRIVE = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
# Dense space: axis 0 = "time off" meaning, axis 1 = unrelated.
TIME_OFF = [1.0, 0.0, 0.0, 0.0]
OTHER = [0.0, 1.0, 0.0, 0.0]


@pytest.fixture
def search() -> Iterator[QdrantIndexSearch]:
    settings = load_settings().model_copy(
        update={"qdrant_collection": f"test_ret_{uuid.uuid4().hex[:8]}", "embed_dim": 4}
    )
    store = QdrantStore(settings)
    bm25 = FastEmbedBm25()

    async def point(
        tenant: uuid.UUID, doc: uuid.UUID, text: str, dense: list[float], source: str = "upload"
    ) -> Point:
        (sparse,) = await bm25.encode_documents([text])
        return Point(
            dense=dense,
            sparse=sparse,
            payload=ChunkPayload(
                tenant_id=tenant,
                document_id=doc,
                version_id=uuid.uuid4(),
                version=1,
                chunk_index=0,
                text=text,
                section=["Policy"],
                page_start=3,
                page_end=3,
                kind="text",
                source=source,  # type: ignore[arg-type]
                title="Handbook",
                filename="handbook.pdf",
            ),
        )

    async def setup() -> None:
        await store.ensure_collection(DEPT.department_id)
        await store.upsert(
            [DEPT.department_id],
            [
                await point(T1, DOC_KEYWORD, "Form HR-17 must be signed by the manager.", OTHER),
                await point(T1, DOC_MEANING, "Staff may take vacation days each year.", TIME_OFF),
                await point(T1, DOC_DRIVE, "Cafeteria opening hours.", OTHER, source="gdrive"),
                await point(T2, uuid.uuid4(), "Form HR-17 vacation days other tenant.", TIME_OFF),
            ],
        )

    asyncio.run(setup())
    yield QdrantIndexSearch(store)

    async def drop() -> None:
        await store.drop_collection(DEPT.department_id)
        await store.close()

    asyncio.run(drop())


def _run(
    search: QdrantIndexSearch,
    tenant: uuid.UUID,
    query: str,
    dense: list[float] | None,
    filters: SearchFilters | None = None,
) -> list[IndexHit]:
    async def go() -> list[IndexHit]:
        sparse = await FastEmbedBm25().encode_query(query)
        return await search.hybrid(tenant, DEPT, dense, sparse, filters or SearchFilters(), 50, 20)

    return asyncio.run(go())


def test_ac_ret_01_hybrid_finds_keyword_and_meaning_matches(search: QdrantIndexSearch) -> None:
    hits = _run(search, T1, "HR-17", TIME_OFF)
    docs = [h.chunk.document_id for h in hits]
    assert DOC_KEYWORD in docs  # only BM25 can find it (dense is OTHER)
    assert DOC_MEANING in docs  # only dense can find it (no shared words)
    assert all(h.dense is not None and len(h.dense) == 4 for h in hits)
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
    top = next(h for h in hits if h.chunk.document_id == DOC_KEYWORD)
    assert (top.chunk.page_start, top.chunk.section, top.chunk.title) == (3, ["Policy"], "Handbook")


def test_ac_ret_02_other_tenant_never_returned(search: QdrantIndexSearch) -> None:
    hits = _run(search, T2, "HR-17 vacation", TIME_OFF)
    assert len(hits) == 1
    assert hits[0].chunk.document_id not in {DOC_KEYWORD, DOC_MEANING, DOC_DRIVE}
    t1_ids = {DOC_KEYWORD, DOC_MEANING}
    assert all(h.chunk.document_id not in t1_ids for h in _run(search, T2, "HR-17", OTHER))


def test_fr_ret_06_document_and_source_filters(search: QdrantIndexSearch) -> None:
    only = _run(search, T1, "HR-17", TIME_OFF, SearchFilters(document_ids=[DOC_MEANING]))
    assert {h.chunk.document_id for h in only} == {DOC_MEANING}
    drive = _run(search, T1, "cafeteria", OTHER, SearchFilters(source="gdrive"))
    assert {h.chunk.document_id for h in drive} == {DOC_DRIVE}


def test_fr_ret_03_single_leg_when_dense_missing(search: QdrantIndexSearch) -> None:
    hits = _run(search, T1, "HR-17", None)
    assert hits and hits[0].chunk.document_id == DOC_KEYWORD
