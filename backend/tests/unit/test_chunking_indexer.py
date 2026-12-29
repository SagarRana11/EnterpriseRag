"""FR-CHK-02/06/07/08, NFR-CHK-02/04, AC-CHK-02..05, BR-CHK-01/02: index job logic on fakes."""

import logging
import uuid

import pytest
import tiktoken

from app.core.ai.llm import LLMUnavailable
from app.modules.access.schemas import Classification
from app.modules.chunking.indexer import (
    CHUNKER_VERSION,
    NO_DEPARTMENT,
    PARSED_UNAVAILABLE,
    IndexDeps,
    RetryLater,
    backoff_s,
    index_document,
    retag_document,
    settle_after_failed_index,
    unindex_document,
)
from app.modules.chunking.schemas import IndexStatus
from app.modules.chunking.service import retag_job_id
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
        self.slept: list[float] = []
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
            sleep=self._sleep,
        )

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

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

    async def spy(department_ids, points):  # type: ignore[no-untyped-def]
        await orig_upsert(department_ids, points)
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
    assert await env.index(doc) == "failed"
    assert env.slept == [10.0, 20.0, 40.0]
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
    env.store.fail = True
    for _ in range(3):
        with pytest.raises(RetryLater):
            await env.index(doc)
    assert await env.index(doc) == "failed"
    with pytest.raises(RetryLater) as r:  # re-trigger: backoff again, not instant failure
        await env.index(doc)
    assert r.value.defer_s == 10.0


class _FlakyEmbedder(FakeEmbedder):
    """Fails the listed calls (1-based), as a timed-out request does."""

    def __init__(self, *failing: int) -> None:
        super().__init__()
        self.failing = failing

    async def embed(self, texts):  # type: ignore[no-untyped-def]
        self.fail = len(self.calls) + 1 in self.failing
        return await super().embed(texts)


@sync
async def test_ac_chk_13_failed_batch_is_retried_alone() -> None:
    env, doc = Env(), uuid.uuid4()
    llm = _ContextLLM()
    env.deps.llm = llm  # type: ignore[assignment]
    env.deps.embed_batch = 4
    env.deps.embedder = flaky = _FlakyEmbedder(2, 3)
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    count = env.repo.rows[doc].chunk_count
    assert count > 8 and llm.calls == count  # contexts written once
    first, second, again, third_try, *rest = flaky.calls
    assert second == again == third_try != first  # only the failed batch is sent again
    sent = [*first, *second, *(t for batch in rest for t in batch)]
    assert len(sent) == len(set(sent)) == count
    assert all(len(batch) <= 4 for batch in flaky.calls)
    assert env.slept == [10.0, 20.0]
    # Each chunk holds the vector of its own text, in order, across batches.
    expected = await FakeEmbedder().embed(sent)
    points = sorted(env.store.points.values(), key=lambda p: p.payload.chunk_index)
    assert [p.dense for p in points] == expected


@sync
async def test_ac_chk_13_each_batch_has_its_own_retries() -> None:
    env, doc = Env(), uuid.uuid4()
    env.deps.embed_batch = 4
    env.deps.embedder = _FlakyEmbedder(1, 2, 3, 5, 6, 7)  # three failures on two batches
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    assert env.slept == [10.0, 20.0, 40.0, 10.0, 20.0, 40.0]


@sync
async def test_ac_chk_13_batch_out_of_retries_fails_and_stores_nothing() -> None:
    env, doc = Env(), uuid.uuid4()
    env.deps.embed_batch = 4
    env.deps.embedder = flaky = _FlakyEmbedder(2, 3, 4, 5)
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "failed"
    assert len(flaky.calls) == 5 and not env.store.points
    assert env.repo.rows[doc].error == "embedding service unavailable"


# --- Spec 013: departments (FR-ACC-09, FR-ACC-15) ------------------------------------------------
D1, D2, D3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def _holding(env: Env, doc: uuid.UUID) -> set[uuid.UUID]:
    return {
        d
        for d, points in env.store.by_dept.items()
        if any(p.payload.document_id == doc for p in points.values())
    }


@sync
async def test_ac_acc_03_document_is_written_to_each_of_its_departments_embedded_once() -> None:
    env, doc = Env(), uuid.uuid4()
    ap = env.reader.put(T, doc, LONG)
    ap.department_ids[:] = [D1, D2]
    ap.classification = Classification.CONFIDENTIAL
    assert await env.index(doc) == "indexed"
    assert _holding(env, doc) == {D1, D2}
    assert env.store.by_dept[D1].keys() == env.store.by_dept[D2].keys()
    assert {p.payload.classification for p in env.store.points.values()} == {"confidential"}
    assert len(env.embedder.calls) == 1  # one embedding run, however many departments


@sync
async def test_fr_acc_09_document_without_a_department_is_not_indexed() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, LONG).department_ids.clear()
    assert await env.index(doc) == "failed"
    assert env.repo.rows[doc].error == NO_DEPARTMENT and not env.store.points


@sync
async def test_ac_acc_07_retag_moves_chunks_without_re_embedding() -> None:
    env, doc = Env(), uuid.uuid4()
    ap = env.reader.put(T, doc, LONG)
    ap.department_ids[:] = [D1, D2]
    assert await retag_document(env.deps, T, doc) == "not_indexed"  # nothing stored yet
    await env.index(doc)
    count, embeds = len(env.store.by_dept[D1]), len(env.embedder.calls)
    ap.department_ids[:] = [D2, D3]
    ap.classification = Classification.PUBLIC
    assert await retag_document(env.deps, T, doc) == "retagged"
    assert _holding(env, doc) == {D2, D3}
    assert len(env.store.by_dept[D3]) == count
    assert {p.payload.classification for p in env.store.points.values()} == {"public"}
    assert len(env.embedder.calls) == embeds
    env.store.fail = True
    with pytest.raises(RetryLater):
        await retag_document(env.deps, T, doc)
    env.reader.delete(T, doc)
    assert await retag_document(env.deps, T, doc) == "gone"


@sync
async def test_br_acc_01_access_changed_while_indexing_ends_under_the_new_tags() -> None:
    """A change made between reading the tags and writing the chunks found nothing to move;
    indexing must apply it, or the chunks stay searchable where the document no longer is."""
    env, doc = Env(), uuid.uuid4()
    ap = env.reader.put(T, doc, LONG)
    ap.department_ids[:] = [D1]
    orig = env.store.upsert

    async def retag_then_write(department_ids, points):  # type: ignore[no-untyped-def]
        assert await retag_document(env.deps, T, doc) == "not_indexed"  # the lost change
        env.reader.active[(T, doc)] = ap.model_copy(
            update={"department_ids": [D2], "classification": Classification.CONFIDENTIAL}
        )
        await orig(department_ids, points)

    env.store.upsert = retag_then_write  # type: ignore[method-assign]
    assert await env.index(doc) == "indexed"
    assert _holding(env, doc) == {D2}
    assert {p.payload.classification for p in env.store.points.values()} == {"confidential"}


@sync
async def test_fr_acc_15_retag_follows_a_second_change_and_each_change_gets_its_own_job() -> None:
    env, doc = Env(), uuid.uuid4()
    ap = env.reader.put(T, doc, LONG)
    ap.department_ids[:] = [D1]
    await env.index(doc)
    env.reader.active[(T, doc)] = ap.model_copy(update={"department_ids": [D2]})
    orig = env.store.sync_document
    calls = 0

    async def change_again(*a, **k):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        out = await orig(*a, **k)
        if calls == 1:  # a second change lands while the first move runs
            env.reader.active[(T, doc)] = ap.model_copy(update={"department_ids": [D3]})
        return out

    env.store.sync_document = change_again  # type: ignore[method-assign]
    assert await retag_document(env.deps, T, doc) == "retagged"
    assert _holding(env, doc) == {D3} and calls == 2
    # Arq drops a job whose id is already running: ids must differ per change.
    assert retag_job_id(doc) != retag_job_id(doc) and str(doc) in retag_job_id(doc)


@sync
async def test_br_acc_01_failed_index_run_still_applies_a_change_made_while_it_ran() -> None:
    """Evaluator round 3, M1: the re-tag waited for the index run's lock and gave up; the
    run then failed. The chunks of the version already stored must still move."""
    env, doc = Env(), uuid.uuid4()
    ap = env.reader.put(T, doc, LONG)
    ap.department_ids[:] = [D1]
    await env.index(doc)
    env.reader.active[(T, doc)] = ap.model_copy(
        update={"department_ids": [D2], "classification": Classification.CONFIDENTIAL}
    )
    await settle_after_failed_index(env.deps, T, doc)
    assert _holding(env, doc) == {D2}
    assert {p.payload.classification for p in env.store.points.values()} == {"confidential"}
    env.store.fail = True  # a store outage here must not replace the job's own outcome
    await settle_after_failed_index(env.deps, T, doc)


class _ContextLLM:
    model = "fake-context"

    def __init__(self, fail: bool = False) -> None:
        self.fail, self.calls = fail, 0

    async def complete(self, messages, max_tokens=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.fail:
            raise LLMUnavailable
        return f"Blurb {self.calls} about invoice payment terms."


@sync
async def test_fr_ck2_07_vectors_use_context_payload_keeps_text() -> None:
    env, doc = Env(), uuid.uuid4()
    env.deps.llm = _ContextLLM()  # type: ignore[assignment]
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    points = sorted(env.store.points.values(), key=lambda p: p.payload.chunk_index)
    assert points[0].payload.context == "Blurb 1 about invoice payment terms."
    assert not points[0].payload.text.startswith("Blurb")  # BR-CK2-01
    assert env.embedder.calls[0][0] == f"{points[0].payload.context}\n\n{points[0].payload.text}"
    assert env.repo.rows[doc].chunker_version == CHUNKER_VERSION


@sync
async def test_fr_ck2_08_llm_failure_still_indexes_with_heading_path() -> None:
    env, doc = Env(), uuid.uuid4()
    env.deps.llm = _ContextLLM(fail=True)  # type: ignore[assignment]
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    assert {p.payload.context for p in env.store.points.values()} == {"Doc > S"}


@sync
async def test_fr_ck2_11_spreadsheet_uses_heading_path_without_llm() -> None:
    env, doc = Env(), uuid.uuid4()
    llm = _ContextLLM()
    env.deps.llm = llm  # type: ignore[assignment]
    ap = env.reader.put(T, doc, LONG)
    ap.mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert await env.index(doc) == "indexed"
    assert llm.calls == 0
    assert {p.payload.context for p in env.store.points.values()} == {"Doc > S"}
    assert env.embedder.calls[0][0].startswith("Doc > S\n\n")  # still embedded (FR-CK2-07)


@sync
async def test_fr_ck2_10_older_chunker_version_is_reindexed() -> None:
    env, doc = Env(), uuid.uuid4()
    env.reader.put(T, doc, LONG)
    await env.index(doc)
    assert await env.index(doc) == "current"
    env.repo.rows[doc].chunker_version = CHUNKER_VERSION - 1
    assert await env.index(doc) == "indexed"
    assert env.repo.rows[doc].chunker_version == CHUNKER_VERSION


@sync
async def test_fr_ck2_09_semantic_threshold_embeds_elements_first() -> None:
    env, doc = Env(), uuid.uuid4()
    env.deps.semantic_threshold = 0.99
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    assert len(env.embedder.calls) == 2  # elements for breaks, then chunks
