"""FR-CHK-05, NFR-CHK-01/02, AC-CHK-05, AC-CHK-06 against real Qdrant and FastEmbed bm25.
Uses its own throwaway collection; embeddings are fixed vectors (no OpenAI in CI)."""

import asyncio
import uuid
from collections.abc import Iterator

import pytest
from qdrant_client import models as qm

from app.core.ai.sparse import FastEmbedBm25
from app.core.config import load_settings
from app.modules.chunking.schemas import ChunkPayload
from app.modules.chunking.vectorstore import DENSE, SPARSE, Point, QdrantStore

pytestmark = pytest.mark.integration

T1, T2 = uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def store() -> Iterator[QdrantStore]:
    settings = load_settings().model_copy(
        update={"qdrant_collection": f"test_chunks_{uuid.uuid4().hex[:8]}", "embed_dim": 4}
    )
    s = QdrantStore(settings)
    asyncio.run(s.ensure_collection())
    yield s

    async def drop() -> None:
        await s._c.delete_collection(settings.qdrant_collection)
        await s.close()

    asyncio.run(drop())


def _points(tenant: uuid.UUID, doc: uuid.UUID, version: uuid.UUID, texts: list[str]) -> list[Point]:
    sparse = asyncio.run(FastEmbedBm25().encode_documents(texts))
    return [
        Point(
            dense=[1.0, float(i), 0.5, 0.25],
            sparse=sparse[i],
            payload=ChunkPayload(
                tenant_id=tenant,
                document_id=doc,
                version_id=version,
                version=1,
                chunk_index=i,
                text=t,
                section=["S"],
                page_start=1,
                page_end=1,
                kind="text",
                source="upload",
                title="T",
                filename="t.txt",
            ),
        )
        for i, t in enumerate(texts)
    ]


def test_ac_chk_05_upsert_is_idempotent_and_collection_bootstrap_repeatable(
    store: QdrantStore,
) -> None:
    doc, v1 = uuid.uuid4(), uuid.uuid4()
    pts = _points(T1, doc, v1, ["alpha invoice terms", "beta payment schedule"])
    asyncio.run(store.upsert(pts))
    asyncio.run(store.upsert(pts))
    asyncio.run(store.ensure_collection())  # second bootstrap is a no-op
    assert asyncio.run(store.count(T1, doc)) == 2


def test_ac_chk_06_tenant_isolation_on_count_and_delete(store: QdrantStore) -> None:
    doc, v = uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert(_points(T1, doc, v, ["shared words here"])))
    # Same document id under another tenant (forged): must stay separate.
    other_v = uuid.uuid4()
    asyncio.run(store.upsert(_points(T2, doc, other_v, ["shared words here"])))
    assert asyncio.run(store.count(T2, doc, v)) == 0
    asyncio.run(store.delete_document(T2, doc))
    assert asyncio.run(store.count(T1, doc)) == 1
    assert asyncio.run(store.count(T2, doc)) == 0


def test_fr_chk_06_delete_other_versions_keeps_new(store: QdrantStore) -> None:
    doc, v1, v2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert(_points(T1, doc, v1, ["old a", "old b"])))
    asyncio.run(store.upsert(_points(T1, doc, v2, ["new a"])))
    asyncio.run(store.delete_other_versions(T1, doc, v2))
    assert asyncio.run(store.count(T1, doc, v1)) == 0
    assert asyncio.run(store.count(T1, doc, v2)) == 1
    asyncio.run(store.delete_version(T1, doc, v2))
    assert asyncio.run(store.count(T1, doc)) == 0


def test_fr_chk_05_sparse_search_with_idf_finds_keyword(store: QdrantStore) -> None:
    doc, v = uuid.uuid4(), uuid.uuid4()
    texts = ["the quarterly invoice", "the holiday policy", "the parking rules"]
    asyncio.run(store.upsert(_points(T1, doc, v, texts)))
    q = asyncio.run(FastEmbedBm25().encode_query("invoice"))

    async def search() -> list[str]:
        res = await store._c.query_points(
            store._name,
            query=qm.SparseVector(indices=q.indices, values=q.values),
            using=SPARSE,
            query_filter=qm.Filter(
                must=[qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=str(T1)))]
            ),
            limit=1,
            with_payload=True,
        )
        return [str((p.payload or {})["text"]) for p in res.points]

    assert asyncio.run(search()) == ["the quarterly invoice"]

    async def info() -> object:
        return (await store._c.get_collection(store._name)).config.params

    params = asyncio.run(info())
    assert params.sparse_vectors[SPARSE].modifier == qm.Modifier.IDF  # type: ignore[attr-defined]
    assert params.vectors[DENSE].size == 4  # type: ignore[attr-defined]


def test_fr_chk_16_payloads_scrolls_one_version_in_order(store: QdrantStore) -> None:
    doc, v1, v2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert(_points(T1, doc, v1, [f"chunk {i}" for i in range(300)])))
    asyncio.run(store.upsert(_points(T1, doc, v2, ["other version"])))
    # Point ids derive from (version, index), so the other tenant needs its own version.
    asyncio.run(store.upsert(_points(T2, doc, uuid.uuid4(), ["other tenant"])))

    got = asyncio.run(store.payloads(T1, doc, v1))

    assert [p.chunk_index for p in got] == list(range(300))
    assert {p.version_id for p in got} == {v1} and {p.tenant_id for p in got} == {T1}
