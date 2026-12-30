"""Retrieval pipeline seam (spec 005 task 004 + 007): `SearchService.search` with a fake per
port. FR-RET-01/05/07/08/11, NFR-RET-04, AC-RET-05, AC-RET-10."""

import logging
import uuid

import pytest

from app.modules.retrieval.schemas import IndexHit, SearchFilters
from app.modules.retrieval.service import (
    SearchParams,
    SearchService,
    SearchUnavailable,
    _readable,
)
from tests.unit.ai_fakes import FakeReranker
from tests.unit.auth_fakes import sync
from tests.unit.chunking_fakes import FakeEmbedder, FakeSparse
from tests.unit.retrieval_fakes import (
    DEPT,
    DEPT_2,
    SCOPE,
    FailingSparse,
    FakeIndexSearch,
    FakeTextRedactor,
    hit,
    scope,
)

TENANT = uuid.uuid4()
PARAMS = SearchParams(prefetch=50, candidates=20, final_k=2, mmr_lambda=0.7)
QUERY = "annual leave days for jane@corp.com"


def _hits() -> list:  # type: ignore[type-arg]
    return [
        hit("cafeteria menu", [0.0, 1.0], 0.9),
        hit("annual leave days policy", [1.0, 0.0], 0.8),
        hit("annual leave days policy copy", [0.99, 0.01], 0.7),
        hit("leave days for parents", [0.6, 0.8], 0.6),
    ]


def _svc(**over: object) -> tuple[SearchService, dict[str, object]]:
    parts: dict[str, object] = {
        "embedder": FakeEmbedder(dim=2),
        "sparse": FakeSparse(),
        "index": FakeIndexSearch(_hits()),
        "reranker": FakeReranker(),
        "redactor": FakeTextRedactor(),
    }
    parts.update(over)
    return SearchService(params=PARAMS, **parts), parts  # type: ignore[arg-type]


@sync
async def test_fr_ret_01_full_pipeline_rerank_then_mmr_with_citations() -> None:
    svc, parts = _svc()
    res = await svc.search(TENANT, QUERY, SearchFilters(source="upload", scope=SCOPE))
    assert res.degraded == []
    texts = [h.text for h in res.hits]
    # Rerank puts both leave-policy chunks on top; MMR drops the near-duplicate copy.
    assert texts == ["annual leave days policy", "leave days for parents"]
    first = res.hits[0]
    assert (first.citation.title, first.citation.version, first.citation.section) == (
        "Handbook",
        2,
        ["Leave", "Annual"],
    )
    assert (first.citation.page_start, first.citation.page_end, first.citation.timestamp_start) == (
        4,
        5,
        None,
    )
    assert (
        first.scores.rrf == 0.8 and first.scores.rerank is not None and first.scores.mmr_rank == 1
    )
    call = parts["index"].calls[0]  # type: ignore[attr-defined]
    assert (call["tenant_id"], call["prefetch"], call["limit"]) == (TENANT, 50, 20)
    assert call["filters"] == SearchFilters(source="upload", scope=SCOPE)


@sync
async def test_ac_ret_10_only_redacted_query_reaches_reranker_encoders_get_original() -> None:
    embedder = FakeEmbedder(dim=2)
    svc, parts = _svc(embedder=embedder)
    await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    ((sent_query, _),) = parts["reranker"].calls  # type: ignore[attr-defined]
    assert "jane@corp.com" not in sent_query and "<EMAIL_ADDRESS#1>" in sent_query
    assert embedder.calls == [[QUERY]]


@sync
async def test_ac_ret_10_redactor_failure_fails_closed(caplog: pytest.LogCaptureFixture) -> None:
    redactor = FakeTextRedactor()
    redactor.fail = True
    svc, parts = _svc(redactor=redactor)
    with caplog.at_level(logging.INFO):
        res = await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    assert parts["reranker"].calls == []  # type: ignore[attr-defined]
    assert res.degraded == ["rerank"]
    assert "jane" not in caplog.text and "annual" not in caplog.text


@sync
async def test_ac_ret_05_rerank_down_keeps_fused_order() -> None:
    reranker = FakeReranker()
    reranker.fail = True
    svc, _ = _svc(reranker=reranker)
    res = await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    assert res.degraded == ["rerank"]
    assert all(h.scores.rerank is None for h in res.hits)
    assert res.hits[0].text == "cafeteria menu"  # highest fused score, MMR still runs


@sync
async def test_ac_ret_05_embedding_down_bm25_only_no_mmr(caplog: pytest.LogCaptureFixture) -> None:
    embedder = FakeEmbedder(dim=2)
    embedder.fail = True
    svc, parts = _svc(embedder=embedder)
    with caplog.at_level(logging.INFO):
        res = await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    assert res.degraded == ["dense", "mmr"]
    assert parts["index"].calls[0]["dense"] is None  # type: ignore[attr-defined]
    assert [h.text for h in res.hits] == [
        "annual leave days policy",
        "annual leave days policy copy",
    ]
    assert all(h.scores.mmr_rank is None for h in res.hits)
    assert "dense" in caplog.text and "annual" not in caplog.text


@sync
async def test_ac_ret_05_index_down_is_unavailable() -> None:
    index = FakeIndexSearch(_hits())
    index.fail = True
    svc, _ = _svc(index=index)
    with pytest.raises(SearchUnavailable):
        await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))


@sync
async def test_ac_ret_05_both_encoders_down_is_unavailable() -> None:
    embedder = FakeEmbedder(dim=2)
    embedder.fail = True
    svc, _ = _svc(embedder=embedder, sparse=FailingSparse())
    with pytest.raises(SearchUnavailable):
        await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))


@sync
async def test_fr_ret_01_sparse_down_alone_is_dense_only_not_degraded() -> None:
    svc, parts = _svc(sparse=FailingSparse())
    res = await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    assert parts["index"].calls[0]["sparse"] is None  # type: ignore[attr-defined]
    assert res.hits and res.degraded == []


@sync
async def test_fr_ret_01_no_hits_is_empty_result() -> None:
    svc, parts = _svc(index=FakeIndexSearch([]))
    res = await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    assert (res.hits, res.degraded) == ([], [])
    assert parts["reranker"].calls == []  # type: ignore[attr-defined]


def test_fr_ret_06_empty_document_ids_rejected() -> None:
    from pydantic import ValidationError

    from app.modules.retrieval.schemas import SearchRequest

    with pytest.raises(ValidationError):
        SearchFilters(document_ids=[])
    with pytest.raises(ValidationError):
        SearchRequest(query="q", document_ids=[])


def _sample(name: str, labels: dict[str, str] | None = None) -> float:
    from app.core.metrics import REGISTRY

    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


@sync
async def test_nfr_ret_02_metrics_per_stage_and_degraded() -> None:
    before = {
        s: _sample("retrieval_stage_duration_seconds_count", {"stage": s})
        for s in ("encode", "hybrid", "rerank", "mmr")
    }
    searches = _sample("retrieval_search_duration_seconds_count")
    rerank_down = _sample("retrieval_degraded_total", {"stage": "rerank"})
    reranker = FakeReranker()
    reranker.fail = True
    svc, _ = _svc(reranker=reranker)
    await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    for s, n in before.items():
        assert _sample("retrieval_stage_duration_seconds_count", {"stage": s}) == n + 1
    assert _sample("retrieval_search_duration_seconds_count") == searches + 1
    assert _sample("retrieval_degraded_total", {"stage": "rerank"}) == rerank_down + 1


@sync
async def test_nfr_ret_04_spans_carry_no_text() -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.modules.retrieval import telemetry

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    old = telemetry._tracer
    telemetry._tracer = provider.get_tracer("test")
    try:
        svc, _ = _svc()
        await svc.search(TENANT, QUERY, SearchFilters(scope=SCOPE))
    finally:
        telemetry._tracer = old
    spans = exporter.get_finished_spans()
    assert {s.name for s in spans} == {
        "retrieval.search",
        "retrieval.encode",
        "retrieval.hybrid",
        "retrieval.rerank",
        "retrieval.mmr",
    }
    dumped = " ".join(str(dict(s.attributes or {})) for s in spans)
    assert "annual" not in dumped and "jane" not in dumped


@sync
async def test_d0111_coverage_best_score_per_query_redacted() -> None:
    svc, parts = _svc()
    texts = ["annual leave days policy", "cafeteria menu"]
    best = await svc.coverage(TENANT, ["annual leave days", "jane@corp.com menu"], texts)
    assert best is not None and best[0] == 1.0 and 0 < best[1] < 1
    sent = [q for q, _ in parts["reranker"].calls]  # type: ignore[attr-defined]
    assert all("jane@corp.com" not in q for q in sent)


@sync
async def test_d0111_coverage_none_when_rerank_down() -> None:
    reranker = FakeReranker()
    reranker.fail = True
    svc, _ = _svc(reranker=reranker)
    assert await svc.coverage(TENANT, ["q"], ["t"]) is None
    assert await svc.coverage(TENANT, ["q"], []) == [0.0]


# --- Spec 013: department scope (FR-ACC-11) ------------------------------------------------------
@sync
async def test_nfr_acc_02_empty_scope_finds_nothing_and_never_queries_the_index() -> None:
    svc, parts = _svc()
    res = await svc.search(TENANT, QUERY, SearchFilters())
    assert res.hits == [] and res.degraded == []
    assert parts["index"].calls == []  # type: ignore[attr-defined]


@sync
async def test_ac_acc_04_fan_out_fuses_departments_and_labels_each_hit() -> None:
    shared = uuid.uuid4()
    index = FakeIndexSearch(
        [],
        by_dept={
            DEPT: [hit("annual leave days policy", [1.0, 0.0], 0.9, doc=shared)],
            DEPT_2: [
                hit("annual leave days policy", [1.0, 0.0], 0.9, doc=shared),
                hit("card payment limits", [0.0, 1.0], 0.5),
            ],
        },
    )
    svc, _ = _svc(index=index)
    res = await svc.search(TENANT, QUERY, SearchFilters(scope=scope(DEPT, DEPT_2)))
    # One call per scoped department, each with that department's classifications.
    assert [c["department"].department_id for c in index.calls] == [DEPT, DEPT_2]  # type: ignore[attr-defined]
    # AC-ACC-03: a document held by both departments comes back once.
    assert sorted(h.text for h in res.hits) == ["annual leave days policy", "card payment limits"]
    by_text = {h.text: h.citation.department_id for h in res.hits}
    assert by_text["card payment limits"] == DEPT_2
    assert by_text["annual leave days policy"] in (DEPT, DEPT_2)
    assert res.degraded == []


@sync
async def test_fr_acc_11_one_department_down_degrades_all_down_is_unavailable() -> None:
    index = FakeIndexSearch(_hits())
    index.down = {DEPT_2}
    svc, _ = _svc(index=index)
    res = await svc.search(TENANT, QUERY, SearchFilters(scope=scope(DEPT, DEPT_2)))
    assert res.hits and "department" in res.degraded
    assert {h.citation.department_id for h in res.hits} == {DEPT}
    index.down = {DEPT, DEPT_2}
    with pytest.raises(SearchUnavailable):
        await svc.search(TENANT, QUERY, SearchFilters(scope=scope(DEPT, DEPT_2)))


@sync
async def test_fr_acc_11_document_in_two_departments_does_not_outrank_a_better_match() -> None:
    shared = uuid.uuid4()
    best = hit("best match", [1.0, 0.0], 0.9)
    dup = hit("in both departments", [0.0, 1.0], 0.5, doc=shared)
    index = FakeIndexSearch([], by_dept={DEPT: [best, dup], DEPT_2: [dup]})
    svc, parts = _svc(index=index)
    await svc.search(TENANT, QUERY, SearchFilters(scope=scope(DEPT, DEPT_2)))
    (_, texts), *_ = parts["reranker"].calls  # type: ignore[attr-defined]
    texts = [t.removeprefix("Handbook\n") for t in texts]  # D-0192
    assert texts == ["best match", "in both departments"]  # fused order handed to the reranker


@sync
async def test_ac_tsq_07_best_child_per_parent_answers_with_the_parent_text() -> None:
    doc, version = uuid.uuid4(), uuid.uuid4()

    def child(text: str, parent: int | None, dense: list[float], score: float) -> IndexHit:
        h = hit(text, dense, score, doc)
        update = {
            "version_id": version,
            "chunk_index": int(score * 100),
            "parent_index": parent,
            "parent_text": None if parent is None else f"parent {parent}",
        }
        return h.model_copy(update={"chunk": h.chunk.model_copy(update=update)})

    hits = [
        child("annual", 0, [1.0, 0.0], 0.9),
        child("annual leave days", 0, [0.9, 0.1], 0.8),
        child("annual leave", 1, [0.0, 1.0], 0.7),
        child("alone", None, [0.5, 0.5], 0.6),
        child("alone too", None, [0.4, 0.6], 0.5),
    ]
    svc = SearchService(
        params=SearchParams(prefetch=50, candidates=20, final_k=5, mmr_lambda=0.7),
        embedder=FakeEmbedder(dim=2),
        sparse=FakeSparse(),
        index=FakeIndexSearch(hits),
        reranker=FakeReranker(),
        redactor=FakeTextRedactor(),
    )
    out = await svc.search(TENANT, "annual leave days", SearchFilters(scope=SCOPE))
    assert out.hits[0].text == "parent 0"
    assert sorted(h.text for h in out.hits) == ["alone", "alone too", "parent 0", "parent 1"]


@sync
async def test_d_0192_reranker_sees_the_redacted_document_name_hits_keep_their_text() -> None:
    def titled(title: str, dense: list[float], score: float) -> IndexHit:
        h = hit("settled within 15 days", dense, score)
        return h.model_copy(update={"chunk": h.chunk.model_copy(update={"title": title})})

    hits = [
        titled("Union_Claim_Policy.pdf", [1.0, 0.0], 0.9),
        titled("UCO_Claims_jane@corp.com_v2.pdf", [0.0, 1.0], 0.8),
    ]
    svc, parts = _svc(index=FakeIndexSearch(hits))
    res = await svc.search(TENANT, "uco claims", SearchFilters(scope=SCOPE))
    ((_, texts),) = parts["reranker"].calls  # type: ignore[attr-defined]
    assert texts[0] == "Union Claim Policy\nsettled within 15 days"
    assert "jane@corp.com" not in texts[1] and "<EMAIL_ADDRESS#1>" in texts[1]
    assert {h.text for h in res.hits} == {"settled within 15 days"}
    assert "UCO_Claims_jane@corp.com_v2.pdf" in {h.citation.title for h in res.hits}


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("UCO_Claim_Policy_2025-27.pdf", "UCO Claim Policy 2025-27"),
        ("Leave policy v1.5", "Leave policy v1.5"),
        ("Handbook", "Handbook"),
    ],
)
def test_d_0192_readable_title(title: str, name: str) -> None:
    assert _readable(title) == name
