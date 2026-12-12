"""Fakes for retrieval ports (C-TST-4)."""

import uuid
from collections.abc import Sequence

from app.core.ai.sparse import SparseVector
from app.core.guardrails.pii import RedactedTexts
from app.modules.retrieval.schemas import IndexedChunk, IndexHit, SearchFilters
from app.modules.retrieval.service import SearchUnavailable


def hit(
    text: str, dense: list[float] | None, score: float, doc: uuid.UUID | None = None
) -> IndexHit:
    return IndexHit(
        chunk=IndexedChunk(
            document_id=doc or uuid.uuid4(),
            version_id=uuid.uuid4(),
            version=2,
            chunk_index=0,
            text=text,
            section=["Leave", "Annual"],
            page_start=4,
            page_end=5,
            kind="text",
            source="upload",
            title="Handbook",
            filename="handbook.pdf",
        ),
        score=score,
        dense=dense,
    )


class FakeIndexSearch:
    def __init__(self, hits: list[IndexHit]) -> None:
        self.hits = hits
        self.calls: list[dict[str, object]] = []
        self.fail = False

    async def hybrid(
        self,
        tenant_id: uuid.UUID,
        dense: list[float] | None,
        sparse: SparseVector | None,
        filters: SearchFilters,
        prefetch: int,
        limit: int,
    ) -> list[IndexHit]:
        self.calls.append(
            {
                "tenant_id": tenant_id,
                "dense": dense,
                "sparse": sparse,
                "filters": filters,
                "prefetch": prefetch,
                "limit": limit,
            }
        )
        if self.fail:
            raise SearchUnavailable
        hits = (
            self.hits
            if dense is not None
            else [h.model_copy(update={"dense": None}) for h in self.hits]
        )
        return hits[:limit]


class FakeTextRedactor:
    """Replaces '@'-words with <EMAIL_ADDRESS>."""

    def __init__(self) -> None:
        self.fail = False

    async def redact_texts(self, texts: Sequence[str]) -> RedactedTexts:
        if self.fail:
            raise RuntimeError("presidio exploded on: " + " ".join(texts))
        out = [" ".join("<EMAIL_ADDRESS>" if "@" in w else w for w in t.split()) for t in texts]
        found = ["EMAIL_ADDRESS"] if any("@" in t for t in texts) else []
        return RedactedTexts(out, found)


class FailingSparse:
    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        raise RuntimeError("bm25 down")

    async def encode_query(self, text: str) -> SparseVector:
        raise RuntimeError("bm25 down")
