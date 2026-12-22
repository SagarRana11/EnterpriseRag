"""Qdrant adapter (FR-CHK-05, ADR-0005). One collection per department (FR-ACC-09, ADR-0009),
each with named vectors `dense` (cosine) and sparse `bm25` (IDF modifier). Every filter carries
tenant_id and document_id (NFR-CHK-01). Point ids are uuid5(version_id, chunk_index), so re-runs
overwrite (NFR-CHK-02) and a document in several departments has the same ids in each."""

import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from qdrant_client import AsyncQdrantClient
from qdrant_client import models as qm
from qdrant_client.http.exceptions import ApiException, ResponseHandlingException

from app.core.ai.sparse import SparseVector
from app.core.config import Settings
from app.modules.chunking.schemas import ChunkPayload

DENSE = "dense"
SPARSE = "bm25"
SAFE_STORE_ERROR = "vector store unavailable"
# source: FR-RET-06; classification: FR-ACC-09
_INDEXED = ("tenant_id", "document_id", "version_id", "source", "classification")


# (tenant, document) -> its departments and classification now, or None if it is gone.
LegacyRoute = Callable[[uuid.UUID, uuid.UUID], Awaitable[tuple[Sequence[uuid.UUID], str] | None]]


class VectorStoreUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__(SAFE_STORE_ERROR)


@dataclass(frozen=True)
class Point:
    dense: list[float]
    sparse: SparseVector
    payload: ChunkPayload

    @property
    def id(self) -> uuid.UUID:
        return point_id(self.payload.version_id, self.payload.chunk_index)


def point_id(version_id: uuid.UUID, chunk_index: int) -> uuid.UUID:
    return uuid.uuid5(version_id, str(chunk_index))


class VectorStore(Protocol):
    async def ensure_collection(self, department_id: uuid.UUID) -> None: ...
    async def upsert(
        self, department_ids: Sequence[uuid.UUID], points: Sequence[Point]
    ) -> None: ...
    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...
    async def delete_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> None: ...
    async def delete_other_versions(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version_id: uuid.UUID
    ) -> None: ...
    async def count(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID | None = None
    ) -> int: ...
    async def payloads(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> list[ChunkPayload]: ...
    async def sync_document(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        department_ids: Sequence[uuid.UUID],
        classification: str,
    ) -> bool: ...


def _match(key: str, value: uuid.UUID) -> qm.FieldCondition:
    return qm.FieldCondition(key=key, match=qm.MatchValue(value=str(value)))


def _doc_filter(
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    not_version_id: uuid.UUID | None = None,
) -> qm.Filter:
    must = [_match("tenant_id", tenant_id), _match("document_id", document_id)]
    if version_id is not None:
        must.append(_match("version_id", version_id))
    must_not = [_match("version_id", not_version_id)] if not_version_id is not None else None
    return qm.Filter(must=must, must_not=must_not)  # type: ignore[arg-type]


def _search_filter(
    tenant_id: uuid.UUID,
    classifications: Sequence[str],
    document_ids: Sequence[uuid.UUID] | None,
    source: str | None,
) -> qm.Filter:
    must: list[qm.Condition] = [
        _match("tenant_id", tenant_id),
        # FR-ACC-11: only the classifications the caller's role may read in this department.
        qm.FieldCondition(key="classification", match=qm.MatchAny(any=list(classifications))),
    ]
    if document_ids is not None:
        must.append(
            qm.FieldCondition(
                key="document_id", match=qm.MatchAny(any=[str(d) for d in document_ids])
            )
        )
    if source is not None:
        must.append(qm.FieldCondition(key="source", match=qm.MatchValue(value=source)))
    return qm.Filter(must=must)


class QdrantStore:
    def __init__(self, settings: Settings, client: AsyncQdrantClient | None = None) -> None:
        self._c = client or AsyncQdrantClient(url=settings.qdrant_url, timeout=30)
        # Collections are `<prefix>_<department uuid hex>`; `<prefix>` alone is the single
        # pre-department collection, read only by `migrate_legacy` (FR-ACC-17).
        self._prefix = settings.qdrant_collection
        self._dim = settings.embed_dim

    async def close(self) -> None:
        await self._c.close()

    def collection(self, department_id: uuid.UUID) -> str:
        return f"{self._prefix}_{department_id.hex}"

    async def _collections(self) -> list[str]:
        """Every department collection that exists."""
        res = await self._call(self._c.get_collections())
        # Prefix + 32 hex digits only: another environment's `<prefix>_x` is not ours.
        mine = re.compile(rf"{re.escape(self._prefix)}_[0-9a-f]{{32}}")
        return sorted(c.name for c in res.collections if mine.fullmatch(c.name))

    async def ensure_collection(self, department_id: uuid.UUID) -> None:
        name = self.collection(department_id)
        try:
            if not await self._c.collection_exists(name):
                await self._c.create_collection(
                    name,
                    vectors_config={
                        DENSE: qm.VectorParams(size=self._dim, distance=qm.Distance.COSINE)
                    },
                    sparse_vectors_config={SPARSE: qm.SparseVectorParams(modifier=qm.Modifier.IDF)},
                )
            for field in _INDEXED:
                await self._c.create_payload_index(
                    name,
                    field,
                    field_schema=qm.KeywordIndexParams(
                        type=qm.KeywordIndexType.KEYWORD, is_tenant=field == "tenant_id"
                    ),
                )
            info = await self._c.get_collection(name)
        except (ApiException, ResponseHandlingException):
            raise VectorStoreUnavailable from None
        vectors = info.config.params.vectors
        dense = vectors.get(DENSE) if isinstance(vectors, dict) else None
        if dense is None or dense.size != self._dim:
            # Changing EMBED_DIM needs a new collection; never mix dimensions.
            raise RuntimeError(f"collection {name} does not match EMBED_DIM={self._dim}")

    async def drop_collection(self, department_id: uuid.UUID) -> None:
        """FR-ACC-16: purge. A collection that is already gone is fine."""
        await self._call(self._c.delete_collection(self.collection(department_id)))

    async def upsert(self, department_ids: Sequence[uuid.UUID], points: Sequence[Point]) -> None:
        """FR-ACC-09: the same points go to each of the document's department collections."""
        if not points:
            return
        structs = [
            qm.PointStruct(
                id=str(p.id),
                vector={
                    DENSE: p.dense,
                    SPARSE: qm.SparseVector(indices=p.sparse.indices, values=p.sparse.values),
                },
                payload=p.payload.model_dump(mode="json"),
            )
            for p in points
        ]
        for department_id in department_ids:
            await self._call(
                self._c.upsert(self.collection(department_id), points=structs, wait=True)
            )

    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._delete(_doc_filter(tenant_id, document_id))

    async def delete_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> None:
        await self._delete(_doc_filter(tenant_id, document_id, version_id=version_id))

    async def delete_other_versions(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version_id: uuid.UUID
    ) -> None:
        await self._delete(_doc_filter(tenant_id, document_id, not_version_id=keep_version_id))

    async def _count(self, name: str, flt: qm.Filter) -> int:
        return (await self._call(self._c.count(name, count_filter=flt, exact=True))).count

    async def count(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID | None = None
    ) -> int:
        """Chunks of the document (each department holds the same set, so the largest)."""
        flt = _doc_filter(tenant_id, document_id, version_id)
        return max([await self._count(n, flt) for n in await self._collections()], default=0)

    async def payloads(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> list[ChunkPayload]:
        """FR-CHK-16: every chunk payload of one version, in chunk order."""
        flt = _doc_filter(tenant_id, document_id, version_id)
        for name in await self._collections():
            points = await self._scroll(name, flt, with_vectors=False)
            if points:
                out = [ChunkPayload.model_validate(p.payload) for p in points]
                return sorted(out, key=lambda c: c.chunk_index)
        return []

    async def department_payloads(
        self, tenant_id: uuid.UUID, department_id: uuid.UUID, limit: int
    ) -> list[ChunkPayload]:
        """Spec 017 (FR-EVL-16): up to `limit` chunk payloads of one department collection."""
        name = self.collection(department_id)
        if name not in await self._collections():
            return []
        points, _ = await self._call(
            self._c.scroll(
                name,
                scroll_filter=qm.Filter(must=[_match("tenant_id", tenant_id)]),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
        )
        return [ChunkPayload.model_validate(p.payload) for p in points]

    async def _scroll(
        self, name: str, flt: qm.Filter | None, with_vectors: bool
    ) -> list[qm.Record]:
        out: list[qm.Record] = []
        offset: qm.ExtendedPointId | None = None
        while True:
            points, offset = await self._call(
                self._c.scroll(
                    name,
                    scroll_filter=flt,
                    limit=256,
                    offset=offset,
                    with_payload=True,
                    with_vectors=with_vectors,
                )
            )
            out += points
            if offset is None:
                return out

    async def _copy(
        self, records: Sequence[qm.Record], target: str, payload: dict[str, str] | None = None
    ) -> None:
        for start in range(0, len(records), 256):
            batch = [
                qm.PointStruct(
                    id=r.id,
                    vector=r.vector,  # type: ignore[arg-type]
                    payload={**(r.payload or {}), **(payload or {})},
                )
                for r in records[start : start + 256]
            ]
            await self._call(self._c.upsert(target, points=batch, wait=True))

    async def sync_document(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        department_ids: Sequence[uuid.UUID],
        classification: str,
    ) -> bool:
        """FR-ACC-15, BR-ACC-01: make the stored chunks match the document's departments and
        classification, without re-embedding. Afterwards every listed department holds every
        chunk of the document that any collection held (all versions: an older one is removed
        by the index cleanup), with this classification, and no other collection holds any.
        Safe to repeat and to run after a half-finished write. False when nothing is stored.
        The caller holds the per-document lock, so no other writer runs meanwhile."""
        flt = _doc_filter(tenant_id, document_id)
        targets = [self.collection(d) for d in department_ids]
        ids: dict[str, set[qm.ExtendedPointId]] = {}
        for name in dict.fromkeys([*await self._collections(), *targets]):
            ids[name] = {r.id for r in await self._scroll(name, flt, with_vectors=False)}
        everything = set().union(*ids.values())
        if not everything:
            return False
        for target in targets:
            missing = everything - ids[target]
            # Take what the target lacks from whichever collections have it.
            for source, have in ids.items():
                wanted = missing & have
                if source == target or not wanted:
                    continue
                records = await self._scroll(source, flt, with_vectors=True)
                await self._copy(
                    [r for r in records if r.id in wanted],
                    target,
                    {"classification": classification},  # never written with the old one
                )
                missing -= wanted
        for name in targets:
            await self._call(
                self._c.set_payload(
                    name, payload={"classification": classification}, points=flt, wait=True
                )
            )
        for name in ids:
            if name not in targets and ids[name]:
                await self._call(
                    self._c.delete(name, points_selector=qm.FilterSelector(filter=flt), wait=True)
                )
        return True

    async def migrate_legacy(self, route: LegacyRoute) -> tuple[int, int]:
        """FR-ACC-17: copy the pre-department collection into department collections, vectors
        as stored (no re-embedding). `route` gives each document's departments and
        classification as they are now, or None for a document that no longer exists: those
        points are skipped, so a deleted document never becomes searchable again. Same point
        ids, so a re-run overwrites. One page in memory at a time. The old collection is left
        in place. Returns (points copied, points skipped)."""
        try:
            exists = await self._c.collection_exists(self._prefix)
        except (ApiException, ResponseHandlingException):
            raise VectorStoreUnavailable from None
        if not exists:
            return 0, 0
        ensured: set[uuid.UUID] = set()
        copied = skipped = 0
        offset: qm.ExtendedPointId | None = None
        while True:
            page, offset = await self._call(
                self._c.scroll(
                    self._prefix, limit=256, offset=offset, with_payload=True, with_vectors=True
                )
            )
            # Routes are looked up per page, so a re-tag made during a long run is seen.
            routes: dict[tuple[str, str], tuple[Sequence[uuid.UUID], str] | None] = {}
            by_target: dict[tuple[uuid.UUID, str], list[qm.Record]] = {}
            for record in page:
                payload = record.payload or {}
                key = (str(payload.get("tenant_id")), str(payload.get("document_id")))
                if key not in routes:
                    try:
                        routes[key] = await route(uuid.UUID(key[0]), uuid.UUID(key[1]))
                    except ValueError:
                        routes[key] = None  # a point with no owner cannot belong anywhere
                target = routes[key]
                if target is None or not target[0]:
                    skipped += 1
                    continue
                copied += 1
                for department_id in target[0]:
                    by_target.setdefault((department_id, target[1]), []).append(record)
            for (department_id, classification), records in by_target.items():
                if department_id not in ensured:
                    await self.ensure_collection(department_id)
                    ensured.add(department_id)
                await self._copy(
                    records, self.collection(department_id), {"classification": classification}
                )
            if offset is None:
                return copied, skipped

    async def legacy_count(self) -> int:
        try:
            if not await self._c.collection_exists(self._prefix):
                return 0
        except (ApiException, ResponseHandlingException):
            raise VectorStoreUnavailable from None
        return (await self._call(self._c.count(self._prefix, exact=True))).count

    async def department_count(self, department_id: uuid.UUID) -> int:
        return (await self._call(self._c.count(self.collection(department_id), exact=True))).count

    async def hybrid(
        self,
        tenant_id: uuid.UUID,
        department_id: uuid.UUID,
        classifications: Sequence[str],
        dense: list[float] | None,
        sparse: SparseVector | None,
        document_ids: Sequence[uuid.UUID] | None,
        source: str | None,
        prefetch: int,
        limit: int,
    ) -> list[qm.ScoredPoint]:
        """FR-RET-03, ADR-0008: one Query API call on one department's collection, dense and
        bm25 prefetch fused by RRF."""
        name = self.collection(department_id)
        flt = _search_filter(tenant_id, classifications, document_ids, source)
        legs: list[tuple[str, list[float] | qm.SparseVector]] = []
        if dense is not None:
            legs.append((DENSE, dense))
        if sparse is not None and sparse.indices:
            legs.append((SPARSE, qm.SparseVector(indices=sparse.indices, values=sparse.values)))
        if not legs or not classifications:
            return []
        common = {
            "query_filter": flt,
            "limit": limit,
            "with_payload": True,
            "with_vectors": [DENSE],
        }
        if len(legs) == 1:
            using, query = legs[0]
            call = self._c.query_points(name, query=query, using=using, **common)  # type: ignore[arg-type]
        else:
            call = self._c.query_points(
                name,
                prefetch=[
                    qm.Prefetch(query=q, using=u, limit=prefetch, filter=flt) for u, q in legs
                ],
                query=qm.FusionQuery(fusion=qm.Fusion.RRF),
                **common,  # type: ignore[arg-type]
            )
        res = await self._call(call)
        return res.points

    async def _delete(self, flt: qm.Filter) -> None:
        """A document's chunks may sit in several department collections: delete in each, and
        in the pre-department collection while it is kept (FR-ACC-17), so a deleted document
        cannot come back through a later migration run."""
        names = await self._collections()
        try:
            if await self._c.collection_exists(self._prefix):
                names.append(self._prefix)
        except (ApiException, ResponseHandlingException):
            raise VectorStoreUnavailable from None
        for name in names:
            await self._call(
                self._c.delete(name, points_selector=qm.FilterSelector(filter=flt), wait=True)
            )

    @staticmethod
    async def _call[T](aw: Awaitable[T]) -> T:
        try:
            return await aw
        except (ApiException, ResponseHandlingException):
            raise VectorStoreUnavailable from None
