"""What ingestion offers to the review step (spec 023): files and state changes of versions."""

import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.modules.ingestion.gate import review_version
from app.modules.ingestion.models import DocumentVersion, VersionStatus
from app.modules.ingestion.notify import NULL_NOTIFIER, IndexNotifier, notify_activated
from app.modules.ingestion.pipeline import should_activate
from app.modules.ingestion.repository import SqlIngestionRepository
from app.modules.ingestion.schemas import (
    ActiveVersion,
    ParsedDocument,
    ReleasedText,
    ReviewVersion,
)
from app.modules.ingestion.storage import ObjectNotFoundError, ObjectStore, parsed_key, review_key

log = logging.getLogger(__name__)

ERR_REVIEW = "Failed: the personal data check could not be completed"
# FR-PII-07: no 0/O and 1/I, people read these aloud.
_CODE_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_CODE_LENGTHS = (4, 4, 4, 5, 5, 6, 8)


class NotReleasable(Exception):  # noqa: N818  # the job tries again
    """The version is not waiting for its review yet, or any more."""


Parse = Callable[[bytes, str, dict[str, str]], Awaitable[ParsedDocument]]


class ReviewedVersions:
    """Implements the port `privacy.service.Versions`."""

    def __init__(
        self,
        engine: AsyncEngine,
        store: ObjectStore,
        notifier: IndexNotifier = NULL_NOTIFIER,
        parse: Parse | None = None,
    ) -> None:
        self._engine = engine
        self._store = store
        self._notifier = notifier
        self._parse = parse  # only the worker has the parser

    def _session(self) -> AsyncSession:
        return AsyncSession(self._engine, expire_on_commit=False)

    async def many(
        self, tenant_id: uuid.UUID, version_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, ReviewVersion]:
        """Versions of live documents only."""
        async with self._session() as session:
            rows = await SqlIngestionRepository(session).with_documents(tenant_id, version_ids)
        return {v.id: review_version(d, v) for d, v in rows}

    async def active(self, tenant_id: uuid.UUID) -> list[ActiveVersion]:
        async with self._session() as session:
            rows = await SqlIngestionRepository(session).active_versions(tenant_id, None, None)
        return [
            ActiveVersion(**review_version(d, v).model_dump(), reviewed=bool(v.reviewed))
            for d, v in rows
        ]

    async def waiting(self, updated_before: datetime, limit: int) -> list[ReviewVersion]:
        async with self._session() as session:
            repo = SqlIngestionRepository(session)
            rows = await repo.stale_versions(VersionStatus.AWAITING_REVIEW, updated_before, limit)
            documents = {v.id: await repo.document(v.tenant_id, v.document_id) for v in rows}
        return [review_version(d, v) for v in rows if (d := documents[v.id]) is not None]

    async def same_file(self, v: ReviewVersion) -> ReviewVersion | None:
        async with self._session() as session:
            repo = SqlIngestionRepository(session)
            document = await repo.document(v.tenant_id, v.document_id)
            versions = await repo.versions(v.tenant_id, [v.document_id])
        own = next((x for x in versions if x.id == v.version_id), None)
        if document is None or own is None:
            return None
        earlier = [
            x
            for x in versions
            if x.version < own.version and x.reviewed and x.object_key == own.object_key
        ]
        newest = max(earlier, key=lambda x: x.version, default=None)
        return review_version(document, newest) if newest is not None else None

    # --- Files --------------------------------------------------------------------------------
    async def save_copy(self, v: ReviewVersion, data: bytes) -> None:
        key = review_key(v.tenant_id, v.document_id, v.version)
        await self._store.put_bytes(key, data, "application/octet-stream")

    async def load_copy(self, v: ReviewVersion) -> bytes | None:
        try:
            return await self._store.get_bytes(review_key(v.tenant_id, v.document_id, v.version))
        except ObjectNotFoundError:
            return None

    async def delete_copy(self, tenant_id: uuid.UUID, document_id: uuid.UUID, version: int) -> None:
        await self._store.delete(review_key(tenant_id, document_id, version))

    async def parse(self, v: ReviewVersion) -> ParsedDocument:
        """From the original, for a version without a usable review copy (FR-PII-27)."""
        if self._parse is None:
            raise RuntimeError("only the worker can parse")
        async with self._session() as session:
            row = await SqlIngestionRepository(session).version_by_id(v.version_id)
        if row is None:
            raise ObjectNotFoundError(str(v.version_id))
        data = await self._store.get_bytes(row.object_key)
        ids = {"document_id": str(v.document_id), "version_id": str(v.version_id)}
        return await self._parse(data, row.filename, ids)

    # --- State changes ------------------------------------------------------------------------
    async def alias_code(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
        """FR-PII-07: made once per document; the unique index settles two equal ones."""
        for length in _CODE_LENGTHS:
            async with self._session() as session:
                document = await SqlIngestionRepository(session).document_by_id_for_update(
                    document_id
                )
                if document is None or document.tenant_id != tenant_id:
                    raise LookupError(str(document_id))
                if document.alias_code:
                    return document.alias_code
                code = "".join(secrets.choice(_CODE_CHARS) for _ in range(length))
                document.alias_code = code
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    continue
                return code
        raise RuntimeError("no free alias code")

    async def set_category(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, category_id: uuid.UUID
    ) -> None:
        async with self._session() as session:
            document = await SqlIngestionRepository(session).document_for_update(
                tenant_id, document_id
            )
            if document is not None:
                document.category_id = category_id
                await session.commit()

    async def release(self, v: ReviewVersion, text: ReleasedText) -> bool:
        """FR-PII-19, BR-PII-03: the approved text becomes the version's text. Safe to repeat.
        False: the document is gone."""
        async with self._session() as session:
            repo = SqlIngestionRepository(session)
            row = await repo.version_by_id(v.version_id)
            if row is None:
                return False
            if row.status not in (VersionStatus.AWAITING_REVIEW, VersionStatus.READY):
                raise NotReleasable(str(row.status))
            if row.status == VersionStatus.AWAITING_REVIEW:
                # Before the state: a `ready` version always has its text.
                await self._store.put_bytes(
                    parsed_key(v.tenant_id, v.document_id, v.version),
                    text.parsed.model_dump_json().encode(),
                    "application/json",
                )
        async with self._session() as session:
            repo = SqlIngestionRepository(session)
            # Same lock order as the pipeline: version, then document.
            row = await repo.version_by_id_for_update(v.version_id)
            document = await repo.document_by_id_for_update(v.document_id)
            if row is None or document is None or document.deleted_at is not None:
                await session.rollback()
                return False
            if row.status == VersionStatus.AWAITING_REVIEW:
                row.status = VersionStatus.READY
                row.reviewed = True
                row.error = None
                row.filename = text.filename
                row.pii_entities = text.entities
                current = (
                    await repo.version_by_id(document.active_version_id)
                    if document.active_version_id
                    else None
                )
                if should_activate(current, row):
                    document.active_version_id = row.id
                    document.title = text.title
            elif row.status != VersionStatus.READY:
                await session.rollback()
                raise NotReleasable(str(row.status))
            active = document.active_version_id == row.id
            await session.commit()
        if active:  # also on a repeated run: the first one may have died before this
            await notify_activated(self._notifier, v.tenant_id, v.document_id)
        return True

    async def _close(self, version_id: uuid.UUID, status: VersionStatus, error: str | None) -> bool:
        async with self._session() as session:
            row = await SqlIngestionRepository(session).version_by_id_for_update(version_id)
            if row is None or row.status != VersionStatus.AWAITING_REVIEW:
                return row is None or row.status == status
            row.status = status
            row.error = error
            await session.commit()
            return True

    async def reject(self, version_id: uuid.UUID) -> bool:
        """FR-PII-20: the original stays (D-0050). False: the ingest job has not let go of the
        version yet."""
        return await self._close(version_id, VersionStatus.REJECTED, None)

    async def fail(self, version_id: uuid.UUID) -> None:
        await self._close(version_id, VersionStatus.FAILED, ERR_REVIEW)

    async def reopen(self, version_id: uuid.UUID) -> bool:
        async with self._session() as session:
            row = await SqlIngestionRepository(session).version_by_id_for_update(version_id)
            if row is None:
                return False
            if row.status == VersionStatus.FAILED and row.error == ERR_REVIEW:
                row.status = VersionStatus.AWAITING_REVIEW
                row.error = None
                await session.commit()
            return row.status == VersionStatus.AWAITING_REVIEW

    async def new_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, user_id: uuid.UUID
    ) -> tuple[ReviewVersion, ReviewVersion] | None:
        """FR-PII-27: (the active version, a new version of the same file that waits). None: the
        document has no active version, or its newest version is not decided yet."""
        async with self._session() as session:
            repo = SqlIngestionRepository(session)
            document = await repo.document_for_update(tenant_id, document_id)
            if document is None or document.active_version_id is None:
                return None
            versions = await repo.versions(tenant_id, [document_id])
            latest = max(versions, key=lambda x: x.version)
            if latest.status in (
                VersionStatus.PENDING,
                VersionStatus.PROCESSING,
                VersionStatus.QUARANTINED,
                VersionStatus.AWAITING_REVIEW,
            ):
                return None
            source = next(x for x in versions if x.id == document.active_version_id)
            same: dict[str, Any] = {
                name: getattr(source, name)
                for name in (
                    "tenant_id",
                    "document_id",
                    "object_key",  # originals are never changed, so both versions share one
                    "filename",
                    "mime_type",
                    "size_bytes",
                    "sha256",
                    "source_revision",
                    "quarantine_reason",
                    "injection_risk",
                    "injection_reason",
                    "injection_incomplete",
                    "injection_reviewed_at",
                    "injection_reviewed_by",
                    "figures_total",
                    "figures_described",
                )
            }
            row = DocumentVersion(
                **same,
                id=uuid.uuid4(),
                version=latest.version + 1,
                status=VersionStatus.AWAITING_REVIEW,
                attempts=1,
                pii_entities=[],
                uploaded_by=user_id,
                needs_review=True,
                reviewed=False,
            )
            await repo.add_version(row)
            out = review_version(document, source), review_version(document, row)
            await session.commit()
        return out
