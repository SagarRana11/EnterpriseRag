"""Reranker port and Cohere adapter (FR-RET-04, C-ARCH-3). Cohere `/v2/rerank` is called over
httpx, no SDK (D-0081). Errors raise `RerankUnavailable` with a safe message: provider errors may
echo the query (NFR-RET-04). The caller degrades to the fused order (FR-RET-08)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.core.config import Settings

COHERE_RERANK_URL = "https://api.cohere.com/v2/rerank"
SAFE_RERANK_ERROR = "rerank service unavailable"


class RerankUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__(SAFE_RERANK_ERROR)


@dataclass(frozen=True)
class Ranked:
    index: int  # position in the texts passed to `rerank`
    score: float


class Reranker(Protocol):
    async def rerank(self, query: str, texts: Sequence[str], top_n: int) -> list[Ranked]: ...


class CohereReranker:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        key = settings.cohere_api_key
        self._headers = {"Authorization": f"Bearer {key.get_secret_value()}"} if key else None
        self._model = settings.rerank_model
        # One pooled client per process: no TLS handshake per search (NFR-RET-01).
        self._client = httpx.AsyncClient(timeout=settings.rerank_timeout_s, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def rerank(self, query: str, texts: Sequence[str], top_n: int) -> list[Ranked]:
        if not texts:
            return []
        if self._headers is None:
            raise RerankUnavailable
        body = {"model": self._model, "query": query, "documents": list(texts), "top_n": top_n}
        try:
            resp = await self._client.post(COHERE_RERANK_URL, json=body, headers=self._headers)
            resp.raise_for_status()
            out = [
                Ranked(int(r["index"]), float(r["relevance_score"])) for r in resp.json()["results"]
            ]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise RerankUnavailable from None
        if any(not 0 <= r.index < len(texts) for r in out):
            raise RerankUnavailable
        return sorted(out, key=lambda r: -r.score)[:top_n]
