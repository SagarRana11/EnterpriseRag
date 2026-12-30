"""Fakes for retrieval ports (C-TST-4)."""

import re
import uuid
from collections.abc import Sequence

from app.core.ai.sparse import SparseVector
from app.core.guardrails.pii import DetectedTexts, Detection, RedactedTexts, mask
from app.modules.access.schemas import Classification, Scope, ScopeEntry
from app.modules.retrieval.schemas import IndexedChunk, IndexHit, SearchFilters
from app.modules.retrieval.service import SearchUnavailable

# Spec 013: one department, every classification; what tests search unless they say otherwise.
DEPT = uuid.UUID("00000000-0000-0000-0000-0000000000d1")
DEPT_2 = uuid.UUID("00000000-0000-0000-0000-0000000000d2")


def scope(*departments: uuid.UUID) -> Scope:
    return Scope(
        entries=tuple(
            ScopeEntry(department_id=d, classifications=tuple(Classification))
            for d in departments or (DEPT,)
        )
    )


SCOPE = scope()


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
    """`hits` answer every department; `by_dept` (when set) answers per department, and a
    department in `down` raises `SearchUnavailable`."""

    def __init__(
        self, hits: list[IndexHit], by_dept: dict[uuid.UUID, list[IndexHit]] | None = None
    ) -> None:
        self.hits = hits
        self.by_dept = by_dept
        self.down: set[uuid.UUID] = set()
        self.calls: list[dict[str, object]] = []
        self.fail = False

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
        self.calls.append(
            {
                "tenant_id": tenant_id,
                "department": department,
                "dense": dense,
                "sparse": sparse,
                "filters": filters,
                "prefetch": prefetch,
                "limit": limit,
            }
        )
        if self.fail or department.department_id in self.down:
            raise SearchUnavailable
        found = (
            self.hits if self.by_dept is None else self.by_dept.get(department.department_id, [])
        )
        hits = [
            h.model_copy(
                update={
                    "department_id": department.department_id,
                    **({} if dense is not None else {"dense": None}),
                }
            )
            for h in found
        ]
        return hits[:limit]


class FakeTextRedactor:
    """Replaces '@'-words with <EMAIL_ADDRESS>."""

    def __init__(self) -> None:
        self.fail = False

    async def detect_texts(self, texts: Sequence[str]) -> DetectedTexts:
        if self.fail:
            raise RuntimeError("presidio exploded on: " + " ".join(texts))
        found = [
            [Detection("EMAIL_ADDRESS", m.start(), m.end(), 1.0) for m in _MAIL.finditer(t)]
            for t in texts
        ]
        return DetectedTexts(found, ["EMAIL_ADDRESS"] if any(found) else [])

    async def redact_texts(self, texts: Sequence[str]) -> RedactedTexts:
        found = await self.detect_texts(texts)
        out = [mask(t, d) for t, d in zip(texts, found.detections, strict=True)]
        return RedactedTexts(out, found.entities)


_MAIL = re.compile(r"\S*@\S*")


class FailingSparse:
    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        raise RuntimeError("bm25 down")

    async def encode_query(self, text: str) -> SparseVector:
        raise RuntimeError("bm25 down")
