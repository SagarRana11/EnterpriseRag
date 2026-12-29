"""AC-AGL-05: `search_many` against real Qdrant + FastEmbed bm25 (fixture from the hybrid
test): multi-query legs fuse, dedupe, rerank once and keep the tenant filter on every leg."""

import asyncio

import pytest

from app.core.ai.sparse import FastEmbedBm25
from app.modules.access.schemas import Scope
from app.modules.chunking.service import QdrantIndexSearch
from app.modules.retrieval.schemas import SearchFilters
from app.modules.retrieval.service import SearchParams, SearchService
from tests.integration.test_retrieval_hybrid_live import DEPT, OTHER, T1, TIME_OFF, search  # noqa: F401
from tests.unit.ai_fakes import FakeReranker
from tests.unit.retrieval_fakes import FakeTextRedactor

pytestmark = pytest.mark.integration


class MeaningEmbedder:
    """Time-off wording maps to the TIME_OFF axis, everything else to OTHER."""

    async def embed_query(self, text: str) -> list[float]:
        t = text.lower()
        return TIME_OFF if any(w in t for w in ("vacation", "holiday", "time off")) else OTHER

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [await self.embed_query(t) for t in texts]


def test_ac_agl_05_multi_query_fuses_and_stays_in_tenant(search: QdrantIndexSearch) -> None:  # noqa: F811
    rr = FakeReranker()
    svc = SearchService(
        embedder=MeaningEmbedder(),  # type: ignore[arg-type]
        sparse=FastEmbedBm25(),
        index=search,
        reranker=rr,
        redactor=FakeTextRedactor(),
        params=SearchParams(prefetch=50, candidates=20, final_k=8, mmr_lambda=0.7),
    )

    async def run() -> list[str]:
        res = await svc.search_many(
            T1,
            "Who signs form HR-17 and how much time off do staff get?",
            ["Form HR-17 signature", "staff time off"],
            ["Employees receive holiday allowance every year."],
            SearchFilters(scope=Scope(entries=(DEPT,))),
        )
        return [h.text for h in res.hits]

    texts = asyncio.run(run())
    assert "Form HR-17 must be signed by the manager." in texts
    assert "Staff may take vacation days each year." in texts
    assert not any("other tenant" in t for t in texts)  # BR-RET-01 on every leg
    assert len(texts) == len(set(texts)) and len(rr.calls) == 1
