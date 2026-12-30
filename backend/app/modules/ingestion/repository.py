"""Persistence for the ingestion module. Internal: other modules use ingestion.service.
Every query filters by tenant_id (NFR-ING-01); soft-deleted documents are invisible."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy import Select, delete, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ingestion.models import (
    ConnectionStatus,
    Document,
    DocumentVersion,
    GdriveConnection,
    GdriveFolder,
    Source,
    VersionStatus,
)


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
    async def active_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int | None
    ) -> list[tuple[Document, DocumentVersion]]: ...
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
    async def version_ids_after(self, after: uuid.UUID | None, limit: int) -> list[uuid.UUID]: ...


class GdriveRepository(IngestionRepository, Protocol):
    """Drive connector persistence (FR-ING-13, FR-ING-14); every call is tenant-scoped."""

    async def connection(self, tenant_id: uuid.UUID) -> GdriveConnection | None: ...
    async def add_connection(self, connection: GdriveConnection) -> None: ...
    async def delete_connection(self, tenant_id: uuid.UUID) -> bool: ...
    async def folders(self, tenant_id: uuid.UUID) -> list[GdriveFolder]: ...
    async def add_folder(self, folder: GdriveFolder) -> None: ...
    async def folder(
        self, tenant_id: uuid.UUID, folder_row_id: uuid.UUID
    ) -> GdriveFolder | None: ...
    async def folder_by_drive_id(
        self, tenant_id: uuid.UUID, folder_id: str
    ) -> GdriveFolder | None: ...
    async def delete_folder(self, folder: GdriveFolder) -> None: ...
    async def drive_document_for_update(
        self, tenant_id: uuid.UUID, file_id: str
    ) -> Document | None: ...
    async def tenants_due_for_sync(self, synced_before: datetime) -> list[uuid.UUID]: ...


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

    async def active_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int | None
    ) -> list[tuple[Document, DocumentVersion]]:
        stmt = (
            select(Document, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.id == Document.active_version_id)
            .where(
                Document.tenant_id == tenant_id,
                DocumentVersion.tenant_id == tenant_id,
                Document.deleted_at.is_(None),
            )
            .order_by(Document.updated_at, Document.id)
            .limit(limit)
        )
        if after is not None:
            # Keyset on (updated_at, id): rows sharing a timestamp are not skipped between pages.
            stmt = stmt.where(tuple_(Document.updated_at, Document.id) > tuple_(*after))
        return [(d, v) for d, v in (await self._session.execute(stmt)).all()]

    async def with_documents(
        self, tenant_id: uuid.UUID, version_ids: Sequence[uuid.UUID]
    ) -> list[tuple[Document, DocumentVersion]]:
        if not version_ids:
            return []
        stmt = (
            select(Document, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(
                DocumentVersion.tenant_id == tenant_id,
                DocumentVersion.id.in_(version_ids),
                Document.deleted_at.is_(None),
            )
        )
        return [(d, v) for d, v in (await self._session.execute(stmt)).all()]

    async def reviewed(
        self, tenant_id: uuid.UUID, refs: Sequence[tuple[uuid.UUID, int]]
    ) -> frozenset[tuple[uuid.UUID, int]]:
        if not refs:
            return frozenset()
        stmt = select(DocumentVersion.document_id, DocumentVersion.version).where(
            DocumentVersion.tenant_id == tenant_id,
            DocumentVersion.document_id.in_({d for d, _ in refs}),
            DocumentVersion.reviewed,
            DocumentVersion.status == VersionStatus.READY,
        )
        rows = {(d, n) for d, n in (await self._session.execute(stmt)).all()}
        return frozenset(rows & set(refs))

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
                # So does a rejection in the review step (FR-PII-20).
                DocumentVersion.needs_review.is_(False),
                DocumentVersion.updated_at >= updated_after,
            )
            .order_by(DocumentVersion.updated_at)
            .limit(limit)
        )
        return list(await self._session.scalars(stmt))

    async def version_ids_after(self, after: uuid.UUID | None, limit: int) -> list[uuid.UUID]:
        stmt = select(DocumentVersion.id).order_by(DocumentVersion.id).limit(limit)
        if after is not None:
            stmt = stmt.where(DocumentVersion.id > after)
        return list(await self._session.scalars(stmt))

    async def connection(self, tenant_id: uuid.UUID) -> GdriveConnection | None:
        stmt = select(GdriveConnection).where(GdriveConnection.tenant_id == tenant_id)
        found: GdriveConnection | None = await self._session.scalar(stmt)
        return found

    async def add_connection(self, connection: GdriveConnection) -> None:
        self._session.add(connection)
        await self._session.flush()

    async def delete_connection(self, tenant_id: uuid.UUID) -> bool:
        # Folders go with it (ON DELETE CASCADE); documents stay (BR-ING-04).
        result = await self._session.execute(
            delete(GdriveConnection).where(GdriveConnection.tenant_id == tenant_id)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def folders(self, tenant_id: uuid.UUID) -> list[GdriveFolder]:
        stmt = (
            select(GdriveFolder)
            .where(GdriveFolder.tenant_id == tenant_id)
            .order_by(GdriveFolder.name, GdriveFolder.id)
        )
        return list(await self._session.scalars(stmt))

    async def add_folder(self, folder: GdriveFolder) -> None:
        self._session.add(folder)
        await self._session.flush()

    async def folder(self, tenant_id: uuid.UUID, folder_row_id: uuid.UUID) -> GdriveFolder | None:
        stmt = select(GdriveFolder).where(
            GdriveFolder.tenant_id == tenant_id, GdriveFolder.id == folder_row_id
        )
        found: GdriveFolder | None = await self._session.scalar(stmt)
        return found

    async def folder_by_drive_id(self, tenant_id: uuid.UUID, folder_id: str) -> GdriveFolder | None:
        stmt = select(GdriveFolder).where(
            GdriveFolder.tenant_id == tenant_id, GdriveFolder.folder_id == folder_id
        )
        found: GdriveFolder | None = await self._session.scalar(stmt)
        return found

    async def delete_folder(self, folder: GdriveFolder) -> None:
        await self._session.delete(folder)
        await self._session.flush()

    async def drive_document_for_update(
        self, tenant_id: uuid.UUID, file_id: str
    ) -> Document | None:
        # Includes soft-deleted documents: an Admin-deleted Drive file is never re-created.
        stmt = (
            select(Document)
            .where(
                Document.tenant_id == tenant_id,
                Document.source == Source.GDRIVE,
                Document.source_ref == file_id,
            )
            .with_for_update()
        )
        doc: Document | None = await self._session.scalar(stmt)
        return doc

    async def tenants_due_for_sync(self, synced_before: datetime) -> list[uuid.UUID]:
        stmt = (
            select(GdriveConnection.tenant_id)
            .join(GdriveFolder, GdriveFolder.connection_id == GdriveConnection.id)
            .where(
                GdriveConnection.status == ConnectionStatus.ACTIVE.value,
                or_(
                    GdriveFolder.last_synced_at.is_(None),
                    GdriveFolder.last_synced_at < synced_before,
                ),
            )
            .distinct()
        )
        return list(await self._session.scalars(stmt))
