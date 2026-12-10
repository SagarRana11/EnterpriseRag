"""FR-CHK-02/06/07/08, NFR-CHK-02/04, AC-CHK-02..05, BR-CHK-01/02: index job logic on fakes."""

import logging
import uuid

import pytest
import tiktoken

from app.modules.chunking.indexer import (
    PARSED_UNAVAILABLE,
    IndexDeps,
    RetryLater,
    backoff_s,
    index_document,
    unindex_document,
)
from app.modules.chunking.schemas import IndexStatus
from app.modules.ingestion.schemas import ActiveParsed
from tests.unit.auth_fakes import sync
from tests.unit.chunking_fakes import FakeChunkRepo, FakeEmbedder, FakeReader, FakeSparse, FakeStore

T = uuid.uuid4()
ENC = tiktoken.get_encoding("cl100k_base")
LONG = " ".join(f"Sentence {i} about invoices and payment terms." for i in range(300))


class Env:
    def __init__(self) -> None:
        self.repo, self.reader = FakeChunkRepo(), FakeReader()
        self.embedder, self.store = FakeEmbedder(), FakeStore()
        self.deps = IndexDeps(
            repo=self.repo,
            reader=self.reader,
            embedder=self.embedder,
            sparse=FakeSparse(),
            store=self.store,
            tokenizer=ENC,
            chunk_tokens=128,
            chunk_overlap=16,
            max_retries=3,
        )

    async def index(self, doc: uuid.UUID) -> str:
        return await index_document(self.deps, T, doc)

    def versions(self, doc: uuid.UUID) -> set[uuid.UUID]:
        return {
            p.payload.version_id for p in self.store.points.values() if p.payload.document_id == doc
        }


@sync
async def test_fr_chk_07_index_sets_state_and_payload() -> None:
    env, doc = Env(), uuid.uuid4()
    ap = env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    st = env.repo.rows[doc]
    assert st.status == IndexStatus.INDEXED
    assert (st.indexed_version_id, st.indexed_version) == (ap.version_id, 1)
    assert st.chunk_count == len(env.store.points) > 1
    p = next(iter(env.store.points.values())).payload
    assert (p.tenant_id, p.document_id, p.title, p.filename, p.source) == (
        T,
        doc,
        "Doc",
        "doc.pdf",
        "upload",
    )
    assert p.section == ["S"] and p.page_start == 1 and p.kind == "text"
    assert all(len(ENC.encode(x.payload.text)) <= 128 for x in env.store.points.values())


@sync
async def test_ac_chk_05_rerun_creates_no_duplicates() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, LONG)
    await env.index(doc)
    n = len(env.store.points)
    env.repo.rows[doc].status = IndexStatus.PENDING  # force a re-run
    await env.index(doc)
    assert len(env.store.points) == n


@sync
async def test_ac_chk_02_new_version_replaces_old_without_gap() -> None:
    env, doc = Env(), uuid.uuid4()
    v1 = env.reader.put(T, doc, "version one text")
    await env.index(doc)
    v2 = env.reader.put(T, doc, "version two text", version=2)
    orig_upsert = env.store.upsert
    seen: list[set[uuid.UUID]] = []

    async def spy(points):  # type: ignore[no-untyped-def]
        await orig_upsert(points)
        seen.append(env.versions(doc))  # right after write: both present, never empty

    env.store.upsert = spy  # type: ignore[method-assign]
    assert await env.index(doc) == "indexed"
    assert seen == [{v1.version_id, v2.version_id}]
    assert env.versions(doc) == {v2.version_id}
    assert env.store.log.index("upsert") < env.store.log.index("delete_other_versions")


@sync
async def test_ac_chk_04_embedding_failure_retries_then_fails_keeping_old_chunks() -> None:
    env, doc = Env(), uuid.uuid4()
    v1 = env.reader.put(T, doc, "old text")
    await env.index(doc)
    env.reader.put(T, doc, "new text", version=2)
    env.embedder.fail = True
    delays = []
    for _ in range(3):
        with pytest.raises(RetryLater) as r:
            await env.index(doc)
        delays.append(r.value.defer_s)
        assert env.repo.rows[doc].status == IndexStatus.PENDING
    assert delays == [10.0, 20.0, 40.0]
    assert await env.index(doc) == "failed"
    st = env.repo.rows[doc]
    assert (st.status, st.error, st.indexed_version_id) == (
        IndexStatus.FAILED,
        "embedding service unavailable",
        v1.version_id,
    )
    assert env.versions(doc) == {v1.version_id}  # old chunks still searchable


@sync
async def test_fr_chk_08_store_failure_on_swap_retries() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "text")
    orig = env.store.delete_other_versions

    async def boom(*a, **k):  # type: ignore[no-untyped-def]
        env.store.delete_other_versions = orig  # type: ignore[method-assign]
        from app.modules.chunking.vectorstore import VectorStoreUnavailable

        raise VectorStoreUnavailable

    env.store.delete_other_versions = boom  # type: ignore[method-assign]
    with pytest.raises(RetryLater):
        await env.index(doc)
    assert await env.index(doc) == "indexed"


@sync
async def test_fr_chk_07_parsed_unavailable_fails_without_retry() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "x")
    env.reader.broken.add(doc)
    assert await env.index(doc) == "failed"
    assert env.repo.rows[doc].error == PARSED_UNAVAILABLE


@sync
async def test_fr_chk_03_empty_document_indexed_with_zero_chunks() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "   ")
    assert await env.index(doc) == "indexed"
    assert env.repo.rows[doc].chunk_count == 0


@sync
async def test_fr_chk_06_stale_version_abandoned_and_rerun() -> None:
    env, doc = Env(), uuid.uuid4()
    v1 = env.reader.put(T, doc, "first")
    holder: dict[str, ActiveParsed] = {}
    env.reader.on_parsed = lambda: holder.setdefault(
        "v2", env.reader.put(T, doc, "second", version=2)
    )
    # v2 activates after the job read v1's version but before parsed: re-read.
    with pytest.raises(RetryLater) as r:
        await env.index(doc)
    assert r.value.defer_s == 0
    assert env.versions(doc) == set()
    assert await env.index(doc) == "indexed"
    assert env.versions(doc) == {holder["v2"].version_id} != {v1.version_id}


@sync
async def test_fr_chk_06_version_change_during_embedding_drops_stale_chunks() -> None:
    env, doc = Env(), uuid.uuid4()
    v1 = env.reader.put(T, doc, "first")
    orig = env.embedder.embed

    async def embed(texts):  # type: ignore[no-untyped-def]
        env.reader.put(T, doc, "second", version=2)
        return await orig(texts)

    env.embedder.embed = embed  # type: ignore[method-assign]
    with pytest.raises(RetryLater):
        await env.index(doc)
    assert v1.version_id not in env.versions(doc)


@sync
async def test_ac_chk_03_deleted_during_indexing_removes_all() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "first")
    orig = env.embedder.embed

    async def embed(texts):  # type: ignore[no-untyped-def]
        env.reader.delete(T, doc)
        return await orig(texts)

    env.embedder.embed = embed  # type: ignore[method-assign]
    assert await env.index(doc) == "removed"
    assert env.versions(doc) == set() and doc not in env.repo.rows


@sync
async def test_ac_chk_03_unindex_removes_document_chunks_only() -> None:
    env, doc, other = Env(), uuid.uuid4(), uuid.uuid4()
    env.reader.put(T, doc, "a")
    env.reader.put(T, other, "b")
    await env.index(doc)
    await env.index(other)
    env.reader.delete(T, doc)
    assert await unindex_document(env.deps, T, doc) == "removed"
    assert env.versions(doc) == set() and env.versions(other) != set()
    assert doc not in env.repo.rows


@sync
async def test_br_chk_02_unindex_ignores_live_document() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "a")
    await env.index(doc)
    assert await unindex_document(env.deps, T, doc) == "live"
    assert env.versions(doc) != set()


@sync
async def test_br_chk_01_no_active_version_unindexes() -> None:
    env, doc = Env(), uuid.uuid4()
    assert await env.index(doc) == "removed"


@sync
async def test_fr_chk_07_already_current_is_noop() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "a")
    await env.index(doc)
    calls = len(env.embedder.calls)
    assert await env.index(doc) == "current"
    assert len(env.embedder.calls) == calls


@sync
async def test_nfr_chk_04_logs_carry_no_chunk_text(caplog: pytest.LogCaptureFixture) -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "TOPSECRETCHUNK text")
    env.embedder.fail = True
    with caplog.at_level(logging.DEBUG):
        for _ in range(4):
            try:
                await env.index(doc)
            except RetryLater:
                pass
    blob = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert "TOPSECRETCHUNK" not in blob


def test_fr_chk_08_backoff() -> None:
    assert [backoff_s(a) for a in (1, 2, 3)] == [10.0, 20.0, 40.0]


@sync
async def test_br_chk_01_cleanup_failure_never_fails_and_sweep_finishes_it() -> None:
    from datetime import UTC, datetime, timedelta

    from app.modules.chunking.indexer import CLEANUP_PENDING
    from app.modules.chunking.sweep import plan_sweep
    from app.modules.chunking.vectorstore import VectorStoreUnavailable

    env, doc = Env(), uuid.uuid4()
    v1 = env.reader.put(T, doc, "old")
    await env.index(doc)
    v2 = env.reader.put(T, doc, "new", version=2)
    orig = env.store.delete_other_versions

    async def down(*a, **k):  # type: ignore[no-untyped-def]
        raise VectorStoreUnavailable

    env.store.delete_other_versions = down  # type: ignore[method-assign]
    for _ in range(6):  # well past the retry budget
        with pytest.raises(RetryLater):
            await env.index(doc)
        st = env.repo.rows[doc]
        assert (st.status, st.indexed_version_id, st.error) == (
            IndexStatus.INDEXED,
            v2.version_id,
            CLEANUP_PENDING,
        )
    plan = await plan_sweep(
        env.repo, _Lister(T, doc, v2.version_id), T, datetime.now(UTC) + timedelta(minutes=1)
    )
    assert plan.index == [(T, doc)]
    env.store.delete_other_versions = orig  # type: ignore[method-assign]
    assert await env.index(doc) == "indexed"
    assert env.versions(doc) == {v2.version_id} and v1.version_id not in env.versions(doc)
    assert env.repo.rows[doc].error is None


class _Lister:
    def __init__(self, tenant: uuid.UUID, doc: uuid.UUID, version: uuid.UUID) -> None:
        self.ref = (tenant, doc, version)

    async def list_ready_versions(self, tenant_id, after, limit=500):  # type: ignore[no-untyped-def]
        from datetime import UTC, datetime

        from app.modules.ingestion.schemas import ReadyVersionRef

        t, d, v = self.ref
        if tenant_id != t or after is not None:
            return []
        return [
            ReadyVersionRef(document_id=d, version_id=v, version=2, changed_at=datetime.now(UTC))
        ]


@sync
async def test_fr_chk_08_new_trigger_after_failed_gets_fresh_budget() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, "text")
    env.embedder.fail = True
    for _ in range(3):
        with pytest.raises(RetryLater):
            await env.index(doc)
    assert await env.index(doc) == "failed"
    with pytest.raises(RetryLater) as r:  # re-trigger: backoff again, not instant failure
        await env.index(doc)
    assert r.value.defer_s == 10.0
