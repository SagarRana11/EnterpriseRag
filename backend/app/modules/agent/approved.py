"""FR-PII-28: what a turn finds in documents released through review is approved for that turn.
Wraps the ports of the graph, so every way to find evidence is covered."""

import logging
import uuid
from collections.abc import Sequence
from typing import Any

from app.core.guardrails.kept import Reviewed, current
from app.modules.access.schemas import Scope
from app.modules.agent.graph import EvidenceSource, Search
from app.modules.retrieval.schemas import Hit, SearchFilters, SearchResult

log = logging.getLogger(__name__)


async def approve_hits(reviewed: Reviewed, tenant_id: uuid.UUID, hits: Sequence[Hit]) -> None:
    kept = current()
    if kept is None or not hits:
        return
    refs = {(h.citation.document_id, h.citation.version) for h in hits}
    try:
        released = await reviewed(tenant_id, sorted(refs))
    except Exception as exc:  # noqa: BLE001  # BR-PII-09: nothing is approved, so all is masked
        log.warning("approved values unavailable", extra={"error": type(exc).__name__})
        return
    for h in hits:
        c = h.citation
        if (c.document_id, c.version) in released:
            own = h.text if h.own_text is None else h.own_text
            kept.approve([own, c.title, c.filename, *c.section])


class ApprovingSearch:
    def __init__(self, inner: Search, reviewed: Reviewed) -> None:
        self._inner = inner
        self._reviewed = reviewed

    async def search(self, tenant_id: Any, query: str, filters: SearchFilters) -> SearchResult:
        result = await self._inner.search(tenant_id, query, filters)
        await approve_hits(self._reviewed, tenant_id, result.hits)
        return result

    async def search_many(
        self,
        tenant_id: Any,
        query: str,
        queries: Sequence[str],
        hyde: Sequence[str],
        filters: SearchFilters,
    ) -> SearchResult:
        result = await self._inner.search_many(tenant_id, query, queries, hyde, filters)
        await approve_hits(self._reviewed, tenant_id, result.hits)
        return result

    async def coverage(
        self, tenant_id: Any, queries: Sequence[str], texts: Sequence[str]
    ) -> list[float] | None:
        return await self._inner.coverage(tenant_id, queries, texts)


class ApprovingSource:
    def __init__(self, inner: EvidenceSource, reviewed: Reviewed) -> None:
        self._inner = inner
        self._reviewed = reviewed

    async def available(self, tenant_id: Any, scope: Scope) -> bool:
        return await self._inner.available(tenant_id, scope)

    async def answer(self, tenant_id: Any, question: str, scope: Scope) -> list[Hit]:
        hits = await self._inner.answer(tenant_id, question, scope)
        await approve_hits(self._reviewed, tenant_id, hits)
        return hits
