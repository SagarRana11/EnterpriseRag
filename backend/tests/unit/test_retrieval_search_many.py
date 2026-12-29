"""FR-AGL-04: `SearchService.search_many` with a fake per port: legs per query and HyDE text,
RRF merge across legs, dedupe by chunk, one rerank against the main question, degradation."""

import uuid

import pytest

from app.core.ai.sparse import SparseVector
from app.modules.access.schemas import ScopeEntry
from app.modules.retrieval.schemas import IndexHit, SearchFilters
from app.modules.retrieval.service import SearchParams, SearchService, SearchUnavailable
from tests.unit.ai_fakes import FakeReranker
from tests.unit.auth_fakes import sync
from tests.unit.chunking_fakes import FakeEmbedder, FakeSparse
from tests.unit.retrieval_fakes import SCOPE, FakeTextRedactor, hit

TENANT = uuid.uuid4()
PARAMS = SearchParams(prefetch=50, candidates=20, final_k=3, mmr_lambda=0.7)
A = hit("annual leave is 24 days", [1.0, 0.0], 0.9)
B = hit("part-time staff leave is pro rata", [0.0, 1.0], 0.8)
C = hit("parking permits", [0.7, 0.7], 0.1)


class LegIndex:
    """Returns hits per leg in call order; records every call."""

    def __init__(self, per_call: list[list[IndexHit]], fail_at: set[int] | None = None) -> None:
        self.per_call = per_call
        self.fail_at = fail_at or set()
        self.calls: list[tuple[uuid.UUID, bool, bool]] = []

    async def hybrid(
        self,
        tenant_id: uuid.UUID,
        department: ScopeEntry,
        dense: list[float] | None,
        sparse: SparseVector | None,
        filters: SearchFilters,
        prefetch: int,
        limit: int,
    ) -> list[IndexHit]:
        n = len(self.calls)
        self.calls.append((tenant_id, dense is not None, sparse is not None))
        if n in self.fail_at:
            raise SearchUnavailable
        return self.per_call[n % len(self.per_call)]


def _svc(index: LegIndex, reranker: FakeReranker | None = None) -> SearchService:
    return SearchService(
        embedder=FakeEmbedder(dim=2),
        sparse=FakeSparse(),
        index=index,
        reranker=reranker or FakeReranker(),
        redactor=FakeTextRedactor(),
        params=PARAMS,
    )


@sync
async def test_fr_agl_04_legs_merged_deduped_reranked_once() -> None:
    index = LegIndex([[A, C], [B, A], [A]])
    rr = FakeReranker()
    res = await _svc(index, rr).search_many(
        TENANT,
        "leave for full-time and part-time staff",
        ["full-time leave", "part-time leave", "Full-time  leave"],  # duplicate after normalise
        ["Staff get 24 days of leave."],
        SearchFilters(scope=SCOPE),
    )
    # main question + 2 unique queries (dense+sparse) + 1 HyDE leg (dense only)
    assert [(d, s) for _, d, s in index.calls] == [(True, True)] * 3 + [(True, False)]
    assert all(t == TENANT for t, _, _ in index.calls)
    texts = [h.text for h in res.hits]
    assert sorted(texts) == sorted({A.chunk.text, B.chunk.text, C.chunk.text})
    assert len(rr.calls) == 1 and rr.calls[0][0] == "leave for full-time and part-time staff"
    assert len(rr.calls[0][1]) == 3  # deduped candidates
    assert res.degraded == []


@sync
async def test_fr_agl_04_failed_leg_skipped_all_failed_raises() -> None:
    res = await _svc(LegIndex([[A], [B]], fail_at={0})).search_many(
        TENANT, "q", ["q2"], [], SearchFilters(scope=SCOPE)
    )
    assert [h.text for h in res.hits] == [B.chunk.text]
    with pytest.raises(SearchUnavailable):
        await _svc(LegIndex([[A]], fail_at={0, 1})).search_many(
            TENANT, "q", ["q2"], [], SearchFilters(scope=SCOPE)
        )


@sync
async def test_fr_agl_04_hyde_equal_to_query_dropped() -> None:
    index = LegIndex([[A]])
    await _svc(index).search_many(TENANT, "q", [], ["Q"], SearchFilters(scope=SCOPE))
    assert len(index.calls) == 1
