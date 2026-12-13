"""Fake retrieval search for agent tests (external to the agent: C-TST-4)."""

import uuid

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
    def __init__(self, hits: list[Hit] | None = None, down: bool = False) -> None:
        self.hits = hits or []
        self.down = down
        self.queries: list[str] = []

    async def search(
        self, tenant_id: uuid.UUID, query: str, filters: SearchFilters
    ) -> SearchResult:
        self.queries.append(query)
        if self.down:
            raise SearchUnavailable
        return SearchResult(hits=self.hits)
