"""In-memory fakes for chunking adapters (C-ARCH-3)."""

import hashlib
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from app.core.ai.embedding import EmbeddingUnavailable
from app.core.ai.sparse import SparseVector
from app.modules.access.schemas import Scope
from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.schemas import ChunkPayload
from app.modules.chunking.vectorstore import Point, VectorStoreUnavailable
from app.modules.ingestion.schemas import (
    ActiveParsed,
    DocumentAccess,
    ParsedDocument,
    ParsedElement,
    ReadyVersionRef,
)


class FakeEmbedder:
    def __init__(self, dim: int = 8) -> None:
        self.dim = dim
        self.calls: list[list[str]] = []
        self.fail = False

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail:
            raise EmbeddingUnavailable
        return [[float(b) for b in hashlib.sha256(t.encode()).digest()[: self.dim]] for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        (vector,) = await self.embed([text])
        return vector


class FakeSparse:
    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        return [await self.encode_query(t) for t in texts]

    async def encode_query(self, text: str) -> SparseVector:
        ids = sorted({abs(hash(w)) % 10_000 for w in text.lower().split()})
        return SparseVector(ids, [1.0] * len(ids))


# Spec 013: the department every test document belongs to unless a test says otherwise.
DEPT = uuid.UUID("00000000-0000-0000-0000-0000000000d1")


class FakeStore:
    """In-memory `VectorStore`: one point map per department collection (FR-ACC-09)."""

    def __init__(self) -> None:
        self.by_dept: dict[uuid.UUID, dict[uuid.UUID, Point]] = {}
        self.fail = False
        self.log: list[str] = []

    @property
    def points(self) -> dict[uuid.UUID, Point]:
        """Every stored point once, whichever departments hold it."""
        out: dict[uuid.UUID, Point] = {}
        for points in self.by_dept.values():
            out.update(points)
        return out

    def _check(self, op: str) -> None:
        self.log.append(op)
        if self.fail:
            raise VectorStoreUnavailable

    async def ensure_collection(self, department_id: uuid.UUID) -> None:
        self._check("ensure")
        self.by_dept.setdefault(department_id, {})

    async def upsert(self, department_ids: Sequence[uuid.UUID], points: Sequence[Point]) -> None:
        self._check("upsert")
        for department_id in department_ids:
            for p in points:
                self.by_dept.setdefault(department_id, {})[p.id] = p

    def _drop(self, keep: Callable[[Point], bool]) -> None:
        self.by_dept = {
            d: {k: p for k, p in points.items() if keep(p)} for d, points in self.by_dept.items()
        }

    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        self._check("delete_document")
        self._drop(
            lambda p: (p.payload.tenant_id, p.payload.document_id) != (tenant_id, document_id)
        )

    async def delete_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> None:
        self._check("delete_version")
        self._drop(
            lambda p: (
                (p.payload.tenant_id, p.payload.document_id, p.payload.version_id)
                != (tenant_id, document_id, version_id)
            )
        )

    async def delete_other_versions(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version_id: uuid.UUID
    ) -> None:
        self._check("delete_other_versions")
        self._drop(
            lambda p: (
                (p.payload.tenant_id, p.payload.document_id) != (tenant_id, document_id)
                or p.payload.version_id == keep_version_id
            )
        )

    async def count(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID | None = None
    ) -> int:
        self._check("count")
        return sum(
            1
            for p in self.points.values()
            if (p.payload.tenant_id, p.payload.document_id) == (tenant_id, document_id)
            and (version_id is None or p.payload.version_id == version_id)
        )

    async def payloads(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> list[ChunkPayload]:
        self._check("payloads")
        return sorted(
            (
                p.payload
                for p in self.points.values()
                if (p.payload.tenant_id, p.payload.document_id, p.payload.version_id)
                == (tenant_id, document_id, version_id)
            ),
            key=lambda c: c.chunk_index,
        )

    async def sync_document(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        department_ids: Sequence[uuid.UUID],
        classification: str,
    ) -> bool:
        self._check("sync_document")

        def mine(p: Point) -> bool:
            return (p.payload.tenant_id, p.payload.document_id) == (tenant_id, document_id)

        found = [p for p in self.points.values() if mine(p)]
        if not found:
            return False
        self._drop(lambda p: not mine(p))
        for department_id in department_ids:
            for p in found:
                moved = Point(
                    dense=p.dense,
                    sparse=p.sparse,
                    payload=p.payload.model_copy(update={"classification": classification}),
                )
                self.by_dept.setdefault(department_id, {})[moved.id] = moved
        return True


class FakeChunkRepo:
    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, ChunkIndexState] = {}
        self.commits = 0

    async def state(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> ChunkIndexState | None:
        r = self.rows.get(document_id)
        return r if r is not None and r.tenant_id == tenant_id else None

    state_for_update = state

    async def states(
        self, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
    ) -> list[ChunkIndexState]:
        return [r for d in document_ids if (r := await self.state(tenant_id, d)) is not None]

    async def add(self, state: ChunkIndexState) -> None:
        self.rows[state.document_id] = state

    async def remove(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        if await self.state(tenant_id, document_id) is not None:
            del self.rows[document_id]

    async def stuck(self, before: datetime) -> list[ChunkIndexState]:
        return [
            r
            for r in self.rows.values()
            if r.status in ("pending", "indexing") and r.updated_at < before
        ]

    async def tenant_states(self, tenant_id: uuid.UUID) -> list[ChunkIndexState]:
        return [r for r in self.rows.values() if r.tenant_id == tenant_id]

    async def tenants(self) -> list[uuid.UUID]:
        return list({r.tenant_id for r in self.rows.values()})

    async def commit(self) -> None:
        self.commits += 1
        now = datetime.now(UTC)
        for r in self.rows.values():
            if r.updated_at is None:
                r.updated_at = now


class FakeReader:
    """Active versions and parsed outputs by document; `on_parsed` hooks run mid-job."""

    def __init__(self) -> None:
        self.active: dict[tuple[uuid.UUID, uuid.UUID], ActiveParsed] = {}
        self.broken: set[uuid.UUID] = set()
        self.on_parsed: Callable[[], object] | None = None

    def put(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, text: str, version: int = 1
    ) -> ActiveParsed:
        ap = ActiveParsed(
            document_id=document_id,
            version_id=uuid.uuid4(),
            version=version,
            title="Doc",
            filename="doc.pdf",
            mime_type="application/pdf",
            source="upload",
            parsed=ParsedDocument(
                page_count=1,
                elements=[ParsedElement(kind="text", text=text, page=1, section=["S"])],
            ),
            department_ids=[DEPT],
        )
        self.active[(tenant_id, document_id)] = ap
        return ap

    def delete(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        self.active.pop((tenant_id, document_id), None)

    async def document_exists(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> bool:
        return (tenant_id, document_id) in self.active

    async def get_active_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ReadyVersionRef | None:
        ap = self.active.get((tenant_id, document_id))
        if ap is None:
            return None
        return ReadyVersionRef(
            document_id=document_id,
            version_id=ap.version_id,
            version=ap.version,
            changed_at=datetime(2026, 1, 1, tzinfo=UTC),
            department_ids=ap.department_ids,
            classification=ap.classification,
        )

    async def is_current(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID, scope: Scope
    ) -> bool:
        ref = await self.get_active_version(tenant_id, document_id)
        return (
            ref is not None
            and ref.version_id == version_id
            and scope.allows(ref.department_ids, ref.classification.value)
        )

    async def list_ready_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int = 500
    ) -> list[ReadyVersionRef]:
        refs = [await self.get_active_version(t, d) for t, d in self.active if t == tenant_id]
        return [r for r in refs if r is not None]

    async def get_document_access(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentAccess | None:
        ap = self.active.get((tenant_id, document_id))
        if ap is None:
            return None
        return DocumentAccess(department_ids=ap.department_ids, classification=ap.classification)

    async def get_active_parsed(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ActiveParsed | None:
        ap = self.active.get((tenant_id, document_id))
        if self.on_parsed is not None:
            hook, self.on_parsed = self.on_parsed, None
            hook()
        if ap is None or document_id in self.broken:
            return None
        return ap


class FakeNotifier:
    def __init__(self, fail: bool = False) -> None:
        self.events: list[tuple[str, uuid.UUID, uuid.UUID]] = []
        self.fail = fail

    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.events.append(("activated", tenant_id, document_id))

    async def document_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.events.append(("deleted", tenant_id, document_id))

    async def document_retagged(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.events.append(("retagged", tenant_id, document_id))
