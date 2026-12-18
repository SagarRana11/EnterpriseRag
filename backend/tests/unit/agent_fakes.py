"""Fake retrieval search for agent tests (external to the agent: C-TST-4)."""

import uuid
from collections.abc import Sequence

from app.modules.retrieval.schemas import (
    Citation,
    Hit,
    SearchFilters,
    SearchResult,
    StageScores,
)
from app.modules.retrieval.service import SearchUnavailable

DOC = uuid.UUID("11111111-1111-1111-1111-111111111111")


def make_hit(text: str, title: str = "Leave policy", page: int = 3) -> Hit:
    return Hit(
        text=text,
        citation=Citation(
            document_id=DOC,
            title=title,
            filename=f"{title}.pdf",
            version=1,
            section=["Annual leave"],
            page_start=page,
            page_end=page,
        ),
        scores=StageScores(rrf=0.5, rerank=0.9, mmr_rank=1),
    )


class FakeSearch:
    def __init__(
        self,
        hits: list[Hit] | None = None,
        down: bool = False,
        many: list[list[Hit]] | None = None,
        coverage: list[list[float]] | None = None,
    ) -> None:
        self.hits = hits or []
        self.down = down
        self.queries: list[str] = []
        self.filters: list[SearchFilters] = []  # FR-ACC-12: what each search was scoped to
        # `search_many` results per call (last one repeats); default: `hits`.
        self.many = many
        self.many_calls: list[tuple[str, list[str], list[str]]] = []
        # `coverage` results per call (last one repeats); default None: LLM judge (D-0111).
        self.coverage_scores = coverage
        self.coverage_calls: list[list[str]] = []

    async def search(
        self, tenant_id: uuid.UUID, query: str, filters: SearchFilters
    ) -> SearchResult:
        self.queries.append(query)
        self.filters.append(filters)
        if self.down:
            raise SearchUnavailable
        return SearchResult(hits=self.hits)

    async def search_many(
        self,
        tenant_id: uuid.UUID,
        query: str,
        queries: Sequence[str],
        hyde: Sequence[str],
        filters: SearchFilters,
    ) -> SearchResult:
        n = len(self.many_calls)
        self.many_calls.append((query, list(queries), list(hyde)))
        self.filters.append(filters)
        if self.down:
            raise SearchUnavailable
        if self.many is None:
            return SearchResult(hits=self.hits)
        return SearchResult(hits=self.many[min(n, len(self.many) - 1)])

    async def coverage(
        self, tenant_id: uuid.UUID, queries: Sequence[str], texts: Sequence[str]
    ) -> list[float] | None:
        n = len(self.coverage_calls)
        self.coverage_calls.append(list(queries))
        if self.coverage_scores is None:
            return None
        return self.coverage_scores[min(n, len(self.coverage_scores) - 1)]
