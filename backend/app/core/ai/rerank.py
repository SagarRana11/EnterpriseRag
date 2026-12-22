"""Reranker port and Cohere adapter (FR-RET-04, C-ARCH-3). Cohere `/v2/rerank` is called over
httpx, no SDK (D-0081). Errors raise `RerankUnavailable` with a safe message: provider errors may
echo the query (NFR-RET-04). The caller degrades to the fused order (FR-RET-08)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.core.config import Settings

COHERE_RERANK_URL = "https://api.cohere.com/v2/rerank"
SAFE_RERANK_ERROR = "rerank service unavailable"

logger = logging.getLogger(__name__)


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
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        key = settings.cohere_api_key
        self._headers = {"Authorization": f"Bearer {key.get_secret_value()}"} if key else None
        self._model = settings.rerank_model
        self._retry_budget_s = settings.rerank_retry_budget_s
        self._sleep = sleep
        # One pooled client per process: no TLS handshake per search (NFR-RET-01).
        self._client = httpx.AsyncClient(timeout=settings.rerank_timeout_s, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def rerank(self, query: str, texts: Sequence[str], top_n: int) -> list[Ranked]:
        if not texts:
            return []
        if self._headers is None:
            logger.info("rerank failed cause=no_api_key")
            raise RerankUnavailable
        body = {"model": self._model, "query": query, "documents": list(texts), "top_n": top_n}
        try:
            resp = await self._client.post(COHERE_RERANK_URL, json=body, headers=self._headers)
            wait = _retry_after_s(resp) if resp.status_code == 429 else None
            # FR-CK2-02: one retry on 429, only when the wait fits the search budget.
            if wait is not None and wait <= self._retry_budget_s:
                logger.info("rerank retry cause=rate_limited wait_s=%.1f", wait)
                await self._sleep(wait)
                resp = await self._client.post(COHERE_RERANK_URL, json=body, headers=self._headers)
            resp.raise_for_status()
            out = [
                Ranked(int(r["index"]), float(r["relevance_score"])) for r in resp.json()["results"]
            ]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            # Type and status only: provider messages may echo the query (NFR-RET-04).
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            logger.info("rerank failed cause=%s status=%s", type(exc).__name__, status)
            raise RerankUnavailable from None
        if any(not 0 <= r.index < len(texts) for r in out):
            logger.info("rerank failed cause=index_out_of_range")
            raise RerankUnavailable
        return sorted(out, key=lambda r: -r.score)[:top_n]


def _retry_after_s(resp: httpx.Response) -> float:
    try:
        return max(float(resp.headers.get("retry-after", "0.2")), 0.0)
    except ValueError:
        return 0.2  # HTTP-date form: treat as unknown, use the short default
