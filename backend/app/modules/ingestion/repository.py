"""Persistence for the ingestion module. Internal: other modules use ingestion.service.
Every query filters by tenant_id (NFR-ING-01); soft-deleted documents are invisible."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ingestion.models import Document, DocumentVersion, VersionStatus


class IngestionRepository(Protocol):
    async def add_document(self, document: Document) -> None: ...
    async def add_version(self, version: DocumentVersion) -> None: ...
    async def document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> Document | None: ...
    async def document_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> Document | None: ...
    async def list_documents(self, tenant_id: uuid.UUID) -> list[Document]: ...
    async def versions(
        self, tenant_id: uuid.UUID, document_ids: Sequence[uuid.UUID]
    ) -> list[DocumentVersion]: ...
    async def version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> DocumentVersion | None: ...
    async def version_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> DocumentVersion | None: ...
    async def commit(self) -> None: ...
    async def rollback(self) -> None: ...


class PipelineRepository(IngestionRepository, Protocol):
    """Worker-side access by id: the job carries only a version id. Tenant isolation holds
    because every row is read and written with its own tenant_id."""

    async def version_by_id_for_update(self, version_id: uuid.UUID) -> DocumentVersion | None: ...
    async def version_by_id(self, version_id: uuid.UUID) -> DocumentVersion | None: ...
    async def document_by_id_for_update(self, document_id: uuid.UUID) -> Document | None: ...
    async def stale_versions(
        self, status: VersionStatus, updated_before: datetime, limit: int
    ) -> list[DocumentVersion]: ...
    async def rejected_since(
        self, updated_after: datetime, limit: int
    ) -> list[DocumentVersion]: ...


class SqlIngestionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_document(self, document: Document) -> None:
        self._session.add(document)
        await self._session.flush()

    async def add_version(self, version: DocumentVersion) -> None:
        self._session.add(version)
        # Flush now so a duplicate (document_id, version) fails here, before the upload.
        await self._session.flush()

    def _live(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> Select[Document]:
        return select(Document).where(
            Document.tenant_id == tenant_id,
            Document.id == document_id,
            Document.deleted_at.is_(None),
        )

    async def document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> Document | None:
        doc: Document | None = await self._session.scalar(self._live(tenant_id, document_id))
        return doc

    async def document_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> Document | None:
        # Row lock serialises concurrent new versions of one document (version numbering).
        stmt = self._live(tenant_id, document_id).with_for_update()
        doc: Document | None = await self._session.scalar(stmt)
        return doc

    async def list_documents(self, tenant_id: uuid.UUID) -> list[Document]:
        stmt = (
            select(Document)
            .where(Document.tenant_id == tenant_id, Document.deleted_at.is_(None))
            .order_by(Document.created_at.desc(), Document.id)
        )
        return list(await self._session.scalars(stmt))

    async def versions(
        self, tenant_id: uuid.UUID, document_ids: Sequence[uuid.UUID]
    ) -> list[DocumentVersion]:
        if not document_ids:
            return []
        stmt = (
            select(DocumentVersion)
            .where(
                DocumentVersion.tenant_id == tenant_id,
                DocumentVersion.document_id.in_(document_ids),
            )
            .order_by(DocumentVersion.document_id, DocumentVersion.version)
        )
        return list(await self._session.scalars(stmt))

    def _version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> Select[DocumentVersion]:
        return (
            select(DocumentVersion)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                DocumentVersion.tenant_id == tenant_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.id == version_id,
                Document.deleted_at.is_(None),
            )
        )

    async def version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> DocumentVersion | None:
        found: DocumentVersion | None = await self._session.scalar(
            self._version(tenant_id, document_id, version_id)
        )
        return found

    async def version_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> DocumentVersion | None:
        stmt = self._version(tenant_id, document_id, version_id).with_for_update(of=DocumentVersion)
        found: DocumentVersion | None = await self._session.scalar(stmt)
        return found

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()

    async def version_by_id_for_update(self, version_id: uuid.UUID) -> DocumentVersion | None:
        stmt = select(DocumentVersion).where(DocumentVersion.id == version_id).with_for_update()
        found: DocumentVersion | None = await self._session.scalar(stmt)
        return found

    async def version_by_id(self, version_id: uuid.UUID) -> DocumentVersion | None:
        found: DocumentVersion | None = await self._session.get(DocumentVersion, version_id)
        return found

    async def document_by_id_for_update(self, document_id: uuid.UUID) -> Document | None:
        # Includes soft-deleted documents: the worker decides what to do with them.
        stmt = select(Document).where(Document.id == document_id).with_for_update()
        doc: Document | None = await self._session.scalar(stmt)
        return doc

    async def stale_versions(
        self, status: VersionStatus, updated_before: datetime, limit: int
    ) -> list[DocumentVersion]:
        stmt = (
            select(DocumentVersion)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                DocumentVersion.status == status,
                DocumentVersion.updated_at < updated_before,
                Document.deleted_at.is_(None),
            )
            .order_by(DocumentVersion.updated_at)
            .limit(limit)
        )
        return list(await self._session.scalars(stmt))

    async def rejected_since(self, updated_after: datetime, limit: int) -> list[DocumentVersion]:
        stmt = (
            select(DocumentVersion)
            .where(
                DocumentVersion.status == VersionStatus.REJECTED,
                # Malware rejections only: quarantine rejections carry a reason (D-0050).
                DocumentVersion.quarantine_reason.is_(None),
                DocumentVersion.updated_at >= updated_after,
            )
            .order_by(DocumentVersion.updated_at)
            .limit(limit)
        )
        return list(await self._session.scalars(stmt))
