"""FR-CHK-05, NFR-CHK-01/02, AC-CHK-05, AC-CHK-06 against real Qdrant and FastEmbed bm25, and
the spec 013 per-department collections (FR-ACC-09, FR-ACC-15, FR-ACC-17). Uses its own
throwaway collection prefix; embeddings are fixed vectors (no OpenAI in CI)."""

import asyncio
import uuid
from collections.abc import Iterator

import pytest
from qdrant_client import models as qm

from app.core.ai.sparse import FastEmbedBm25
from app.core.config import load_settings
from app.modules.chunking.schemas import ChunkPayload
from app.modules.chunking.vectorstore import DENSE, SPARSE, Point, QdrantStore, _doc_filter

pytestmark = pytest.mark.integration

T1, T2 = uuid.uuid4(), uuid.uuid4()
D1, D2, D3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()  # departments


@pytest.fixture
def store() -> Iterator[QdrantStore]:
    settings = load_settings().model_copy(
        update={"qdrant_collection": f"test_chunks_{uuid.uuid4().hex[:8]}", "embed_dim": 4}
    )
    s = QdrantStore(settings)
    asyncio.run(s.ensure_collection(D1))
    yield s

    async def drop() -> None:
        for name in await s._collections():
            await s._c.delete_collection(name)
        await s._c.delete_collection(settings.qdrant_collection)  # legacy, if a test made it
        await s.close()

    asyncio.run(drop())


def _points(
    tenant: uuid.UUID,
    doc: uuid.UUID,
    version: uuid.UUID,
    texts: list[str],
    classification: str = "internal",
) -> list[Point]:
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
                classification=classification,  # type: ignore[arg-type]
            ),
        )
        for i, t in enumerate(texts)
    ]


def test_ac_chk_05_upsert_is_idempotent_and_collection_bootstrap_repeatable(
    store: QdrantStore,
) -> None:
    doc, v1 = uuid.uuid4(), uuid.uuid4()
    pts = _points(T1, doc, v1, ["alpha invoice terms", "beta payment schedule"])
    asyncio.run(store.upsert([D1], pts))
    asyncio.run(store.upsert([D1], pts))
    asyncio.run(store.ensure_collection(D1))  # second bootstrap is a no-op
    assert asyncio.run(store.count(T1, doc)) == 2


def test_ac_chk_06_tenant_isolation_on_count_and_delete(store: QdrantStore) -> None:
    doc, v = uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert([D1], _points(T1, doc, v, ["shared words here"])))
    # Same document id under another tenant (forged): must stay separate.
    other_v = uuid.uuid4()
    asyncio.run(store.upsert([D1], _points(T2, doc, other_v, ["shared words here"])))
    assert asyncio.run(store.count(T2, doc, v)) == 0
    asyncio.run(store.delete_document(T2, doc))
    assert asyncio.run(store.count(T1, doc)) == 1
    assert asyncio.run(store.count(T2, doc)) == 0


def test_fr_chk_06_delete_other_versions_keeps_new(store: QdrantStore) -> None:
    doc, v1, v2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert([D1], _points(T1, doc, v1, ["old a", "old b"])))
    asyncio.run(store.upsert([D1], _points(T1, doc, v2, ["new a"])))
    asyncio.run(store.delete_other_versions(T1, doc, v2))
    assert asyncio.run(store.count(T1, doc, v1)) == 0
    assert asyncio.run(store.count(T1, doc, v2)) == 1
    asyncio.run(store.delete_version(T1, doc, v2))
    assert asyncio.run(store.count(T1, doc)) == 0


def test_fr_chk_05_sparse_search_with_idf_finds_keyword(store: QdrantStore) -> None:
    doc, v = uuid.uuid4(), uuid.uuid4()
    texts = ["the quarterly invoice", "the holiday policy", "the parking rules"]
    asyncio.run(store.upsert([D1], _points(T1, doc, v, texts)))
    q = asyncio.run(FastEmbedBm25().encode_query("invoice"))

    async def search() -> list[str]:
        res = await store._c.query_points(
            store.collection(D1),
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
        return (await store._c.get_collection(store.collection(D1))).config.params

    params = asyncio.run(info())
    assert params.sparse_vectors[SPARSE].modifier == qm.Modifier.IDF  # type: ignore[attr-defined]
    assert params.vectors[DENSE].size == 4  # type: ignore[attr-defined]


def test_fr_chk_16_payloads_scrolls_one_version_in_order(store: QdrantStore) -> None:
    doc, v1, v2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert([D1], _points(T1, doc, v1, [f"chunk {i}" for i in range(300)])))
    asyncio.run(store.upsert([D1], _points(T1, doc, v2, ["other version"])))
    # Point ids derive from (version, index), so the other tenant needs its own version.
    asyncio.run(store.upsert([D1], _points(T2, doc, uuid.uuid4(), ["other tenant"])))

    got = asyncio.run(store.payloads(T1, doc, v1))

    assert [p.chunk_index for p in got] == list(range(300))
    assert {p.version_id for p in got} == {v1} and {p.tenant_id for p in got} == {T1}


# --- Spec 013 --------------------------------------------------------------------------------
def _texts(
    store: QdrantStore, dept: uuid.UUID, levels: list[str], tenant: uuid.UUID = T1
) -> list[str]:
    q = asyncio.run(FastEmbedBm25().encode_query("ledger"))
    pts = asyncio.run(store.hybrid(tenant, dept, levels, None, q, None, None, 10, 10))
    return sorted(str((p.payload or {})["text"]) for p in pts)


def test_ac_acc_02_search_stays_in_one_department_and_its_classifications(
    store: QdrantStore,
) -> None:
    asyncio.run(store.ensure_collection(D2))
    hr, pay = uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert([D1], _points(T1, hr, uuid.uuid4(), ["hr ledger open"])))
    asyncio.run(
        store.upsert([D1], _points(T1, hr, uuid.uuid4(), ["hr ledger secret"], "confidential"))
    )
    asyncio.run(store.upsert([D2], _points(T1, pay, uuid.uuid4(), ["payments ledger"])))
    assert _texts(store, D1, ["public", "internal"]) == ["hr ledger open"]
    assert _texts(store, D1, ["public", "internal", "confidential"]) == [
        "hr ledger open",
        "hr ledger secret",
    ]
    assert _texts(store, D2, ["public", "internal", "confidential"]) == ["payments ledger"]
    assert _texts(store, D1, []) == []  # no readable classification: nothing


def test_ac_acc_03_ac_acc_07_multi_department_write_then_retag_without_new_vectors(
    store: QdrantStore,
) -> None:
    for d in (D2, D3):
        asyncio.run(store.ensure_collection(d))
    doc, v = uuid.uuid4(), uuid.uuid4()
    asyncio.run(store.upsert([D1, D2], _points(T1, doc, v, ["shared ledger a", "shared ledger b"])))
    both = ["shared ledger a", "shared ledger b"]
    assert _texts(store, D1, ["internal"]) == both and _texts(store, D2, ["internal"]) == both
    assert asyncio.run(store.count(T1, doc)) == 2  # per department, not the sum

    assert asyncio.run(store.sync_document(T1, doc, [D2, D3], "confidential")) is True
    assert _texts(store, D1, ["public", "internal", "confidential"]) == []
    assert _texts(store, D3, ["confidential"]) == both  # copied with its vectors
    assert _texts(store, D2, ["internal"]) == []  # classification changed in place
    assert _texts(store, D2, ["confidential"]) == both
    assert asyncio.run(store.sync_document(T1, uuid.uuid4(), [D1], "public")) is False

    asyncio.run(store.delete_document(T1, doc))  # removed from every department
    assert asyncio.run(store.count(T1, doc)) == 0
    asyncio.run(store.drop_collection(D3))  # FR-ACC-16
    assert asyncio.run(store._c.collection_exists(store.collection(D3))) is False


def test_ac_acc_08_legacy_collection_is_copied_to_one_department_counts_match(
    store: QdrantStore,
) -> None:
    async def make_legacy(points: list[Point]) -> None:
        # The pre-department layout: one collection named by the bare prefix.
        await store._c.create_collection(
            store._prefix,
            vectors_config={DENSE: qm.VectorParams(size=4, distance=qm.Distance.COSINE)},
            sparse_vectors_config={SPARSE: qm.SparseVectorParams(modifier=qm.Modifier.IDF)},
        )
        await store._c.upsert(
            store._prefix,
            points=[
                qm.PointStruct(
                    id=str(p.id),
                    vector={
                        DENSE: p.dense,
                        SPARSE: qm.SparseVector(indices=p.sparse.indices, values=p.sparse.values),
                    },
                    payload=p.payload.model_dump(mode="json", exclude={"classification"}),
                )
                for p in points
            ],
            wait=True,
        )

    kept, moved, deleted, late = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    routes: dict[uuid.UUID, tuple[list[uuid.UUID], str] | None] = {
        kept: ([D2], "internal"),  # untouched since the upgrade: Unassigned
        moved: ([D1, D3], "confidential"),  # re-tagged before the migration ran
        deleted: None,  # deleted after the upgrade
        late: ([D2], "internal"),
    }

    async def route(tenant: uuid.UUID, doc: uuid.UUID) -> tuple[list[uuid.UUID], str] | None:
        assert tenant == T1
        return routes[doc]

    assert asyncio.run(store.migrate_legacy(route)) == (0, 0)  # nothing to migrate
    asyncio.run(store.ensure_collection(D3))
    pts = [
        *_points(T1, kept, uuid.uuid4(), [f"old ledger {i}" for i in range(300)]),
        *_points(T1, moved, uuid.uuid4(), ["moved ledger a", "moved ledger b"]),
        *_points(T1, deleted, uuid.uuid4(), ["deleted ledger"]),
        *_points(T1, late, uuid.uuid4(), ["late ledger"]),
    ]
    asyncio.run(make_legacy(pts))
    # Deleting a document that is still only in the old collection removes it there too.
    asyncio.run(store.delete_document(T1, late))
    routes[late] = None
    assert asyncio.run(store.legacy_count()) == 303

    assert asyncio.run(store.migrate_legacy(route)) == (302, 1)  # copied + skipped == legacy
    assert asyncio.run(store.migrate_legacy(route)) == (302, 1)  # safe to repeat
    assert asyncio.run(store.department_count(D2)) == 300  # D2 creates on demand
    assert asyncio.run(store.count(T1, deleted)) == 0  # never searchable again
    assert _texts(store, D1, ["confidential"]) == ["moved ledger a", "moved ledger b"]
    assert _texts(store, D3, ["confidential"]) == ["moved ledger a", "moved ledger b"]
    assert _texts(store, D1, ["public", "internal"]) == []
    assert len(_texts(store, D2, ["internal"])) == 10  # searchable, classification filled in
    assert not any("moved" in t or "deleted" in t for t in _texts(store, D2, ["internal"]))


def _held(store: QdrantStore, doc: uuid.UUID) -> dict[str, int]:
    async def go() -> dict[str, int]:
        out = {}
        for label, dept in (("D1", D1), ("D2", D2), ("D3", D3)):
            out[label] = await store._count(store.collection(dept), _doc_filter(T1, doc))
        return out

    return asyncio.run(go())


def test_br_acc_01_sync_reconciles_every_collection_and_version(store: QdrantStore) -> None:
    """Evaluator round 2, N1 and N3: the state after an index run raced a re-tag, or after a
    half-finished write. One sync must leave the listed departments complete and all others
    empty, whatever was where."""
    for d in (D2, D3):
        asyncio.run(store.ensure_collection(d))
    doc, v1, v2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    old = _points(T1, doc, v1, ["old a", "old b"])
    new = _points(T1, doc, v2, ["new a", "new b", "new c"], "confidential")
    # The re-tag moved v1 to D3; the index run then wrote v2 where it had read: D1 and D2.
    asyncio.run(store.upsert([D3], old))
    asyncio.run(store.upsert([D1, D2], new))

    assert asyncio.run(store.sync_document(T1, doc, [D2, D3], "internal")) is True
    assert _held(store, doc) == {"D1": 0, "D2": 5, "D3": 5}  # both versions in both, none in D1
    assert asyncio.run(store.count(T1, doc, v2)) == 3
    assert len(_texts_of(store, D3, doc)) == 5
    assert asyncio.run(store.sync_document(T1, doc, [D2, D3], "internal")) is True  # repeatable
    assert _held(store, doc) == {"D1": 0, "D2": 5, "D3": 5}

    # N3: written to D1 by a failed run, tagged D2 only now.
    asyncio.run(store.upsert([D1], new))
    assert asyncio.run(store.sync_document(T1, doc, [D2], "internal")) is True
    assert _held(store, doc) == {"D1": 0, "D2": 5, "D3": 0}


def _texts_of(store: QdrantStore, dept: uuid.UUID, doc: uuid.UUID) -> list[str]:
    async def go() -> list[str]:
        records = await store._scroll(
            store.collection(dept), _doc_filter(T1, doc), with_vectors=False
        )
        assert {(r.payload or {})["classification"] for r in records} == {"internal"}
        return [str((r.payload or {})["text"]) for r in records]

    return asyncio.run(go())


def test_br_acc_01_one_writer_per_document() -> None:
    """Evaluator round 2, N2: two jobs on one document interleaved could delete every chunk.
    The second job does not start while the first holds the document; another document does."""
    from arq import Retry

    from app.core.db import create_engine
    from app.modules.chunking.jobs import _document_lock

    async def go() -> None:
        engine = create_engine(load_settings())
        ctx = {"db_engine": engine}
        doc, other = str(uuid.uuid4()), str(uuid.uuid4())
        try:
            async with _document_lock(ctx, doc):
                with pytest.raises(Retry):
                    async with _document_lock(ctx, doc):
                        raise AssertionError("second writer got in")
                async with _document_lock(ctx, other):
                    pass
            async with _document_lock(ctx, doc):  # released on exit
                pass
        finally:
            await engine.dispose()

    asyncio.run(go())
