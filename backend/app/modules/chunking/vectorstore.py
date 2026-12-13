"""Qdrant adapter (FR-CHK-05, ADR-0005). One collection, named vectors `dense` (cosine) and
sparse `bm25` (IDF modifier). Every filter carries tenant_id and document_id (NFR-CHK-01).
Point ids are uuid5(version_id, chunk_index), so re-runs overwrite (NFR-CHK-02)."""

import uuid
from collections.abc import Awaitable, Sequence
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
_INDEXED = ("tenant_id", "document_id", "version_id", "source")  # source: FR-RET-06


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
    async def ensure_collection(self) -> None: ...
    async def upsert(self, points: Sequence[Point]) -> None: ...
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
    tenant_id: uuid.UUID, document_ids: Sequence[uuid.UUID] | None, source: str | None
) -> qm.Filter:
    must: list[qm.Condition] = [_match("tenant_id", tenant_id)]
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
        self._name = settings.qdrant_collection
        self._dim = settings.embed_dim

    async def close(self) -> None:
        await self._c.close()

    async def ensure_collection(self) -> None:
        try:
            if not await self._c.collection_exists(self._name):
                await self._c.create_collection(
                    self._name,
                    vectors_config={
                        DENSE: qm.VectorParams(size=self._dim, distance=qm.Distance.COSINE)
                    },
                    sparse_vectors_config={SPARSE: qm.SparseVectorParams(modifier=qm.Modifier.IDF)},
                )
            for field in _INDEXED:
                await self._c.create_payload_index(
                    self._name,
                    field,
                    field_schema=qm.KeywordIndexParams(
                        type=qm.KeywordIndexType.KEYWORD, is_tenant=field == "tenant_id"
                    ),
                )
            info = await self._c.get_collection(self._name)
        except (ApiException, ResponseHandlingException):
            raise VectorStoreUnavailable from None
        vectors = info.config.params.vectors
        dense = vectors.get(DENSE) if isinstance(vectors, dict) else None
        if dense is None or dense.size != self._dim:
            # Changing EMBED_DIM needs a new collection; never mix dimensions.
            raise RuntimeError(f"collection {self._name} does not match EMBED_DIM={self._dim}")

    async def upsert(self, points: Sequence[Point]) -> None:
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
        await self._call(self._c.upsert(self._name, points=structs, wait=True))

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

    async def count(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID | None = None
    ) -> int:
        res = await self._call(
            self._c.count(
                self._name, count_filter=_doc_filter(tenant_id, document_id, version_id), exact=True
            )
        )
        return res.count

    async def payloads(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> list[ChunkPayload]:
        """FR-CHK-16: every chunk payload of one version, in chunk order."""
        flt = _doc_filter(tenant_id, document_id, version_id)
        out: list[ChunkPayload] = []
        offset: qm.ExtendedPointId | None = None
        while True:
            points, offset = await self._call(
                self._c.scroll(
                    self._name,
                    scroll_filter=flt,
                    limit=256,
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
            )
            out += [ChunkPayload.model_validate(p.payload) for p in points]
            if offset is None:
                break
        return sorted(out, key=lambda c: c.chunk_index)

    async def hybrid(
        self,
        tenant_id: uuid.UUID,
        dense: list[float] | None,
        sparse: SparseVector | None,
        document_ids: Sequence[uuid.UUID] | None,
        source: str | None,
        prefetch: int,
        limit: int,
    ) -> list[qm.ScoredPoint]:
        """FR-RET-03, ADR-0008: one Query API call, dense and bm25 prefetch fused by RRF."""
        flt = _search_filter(tenant_id, document_ids, source)
        legs: list[tuple[str, list[float] | qm.SparseVector]] = []
        if dense is not None:
            legs.append((DENSE, dense))
        if sparse is not None and sparse.indices:
            legs.append((SPARSE, qm.SparseVector(indices=sparse.indices, values=sparse.values)))
        if not legs:
            return []
        common = {
            "query_filter": flt,
            "limit": limit,
            "with_payload": True,
            "with_vectors": [DENSE],
        }
        if len(legs) == 1:
            using, query = legs[0]
            call = self._c.query_points(self._name, query=query, using=using, **common)  # type: ignore[arg-type]
        else:
            call = self._c.query_points(
                self._name,
                prefetch=[
                    qm.Prefetch(query=q, using=u, limit=prefetch, filter=flt) for u, q in legs
                ],
                query=qm.FusionQuery(fusion=qm.Fusion.RRF),
                **common,  # type: ignore[arg-type]
            )
        res = await self._call(call)
        return res.points

    async def _delete(self, flt: qm.Filter) -> None:
        await self._call(
            self._c.delete(self._name, points_selector=qm.FilterSelector(filter=flt), wait=True)
        )

    @staticmethod
    async def _call[T](aw: Awaitable[T]) -> T:
        try:
            return await aw
        except (ApiException, ResponseHandlingException):
            raise VectorStoreUnavailable from None
