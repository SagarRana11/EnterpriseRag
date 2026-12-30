"""Persistence of the privacy module. Reads are tenant-scoped, except by the worker, which only
knows ids."""

import uuid
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.privacy.models import (
    AuditRow,
    Category,
    Policy,
    Review,
    ReviewCount,
    ReviewRequest,
)
from app.modules.privacy.schemas import Level, ReviewState

Row = Category | Policy | Review | ReviewCount | ReviewRequest | AuditRow
Cursor = tuple[datetime, uuid.UUID]


class PrivacyRepository(Protocol):
    def add(self, *rows: Row) -> None: ...
    async def commit(self) -> None: ...
    async def rollback(self) -> None: ...
    async def seed_categories(self, rows: Sequence[dict[str, Any]]) -> None: ...
    async def categories(self, tenant_id: uuid.UUID) -> list[Category]: ...
    async def share_policies(self, tenant_id: uuid.UUID) -> None: ...
    async def lock_policy(self, tenant_id: uuid.UUID | None, level: Level) -> None: ...
    async def policies(
        self, tenant_id: uuid.UUID | None, level: Level, category_id: uuid.UUID | None
    ) -> list[Policy]: ...
    async def policy(
        self,
        tenant_id: uuid.UUID | None,
        level: Level,
        category_id: uuid.UUID | None,
        version: int | None = None,
    ) -> Policy | None: ...
    async def review(
        self, review_id: uuid.UUID, tenant_id: uuid.UUID | None = None, lock: bool = False
    ) -> Review | None: ...
    async def review_of(self, version_id: uuid.UUID) -> Review | None: ...
    async def reviews(
        self,
        tenant_id: uuid.UUID | None,
        states: Collection[ReviewState] | None = None,
        version_ids: Collection[uuid.UUID] | None = None,
        document_ids: Collection[uuid.UUID] | None = None,
    ) -> list[Review]: ...
    async def requests(self, review_ids: Collection[uuid.UUID]) -> list[ReviewRequest]: ...
    async def request(
        self, request_id: uuid.UUID, review_id: uuid.UUID
    ) -> ReviewRequest | None: ...
    async def replace_counts(self, review_id: uuid.UUID, rows: Sequence[ReviewCount]) -> None: ...
    async def counts(self, review_ids: Collection[uuid.UUID]) -> list[ReviewCount]: ...
    async def viewed_since(
        self, review_id: uuid.UUID, user_id: uuid.UUID, since: datetime
    ) -> bool: ...
    async def viewed(
        self, review_ids: Collection[uuid.UUID], user_id: uuid.UUID
    ) -> set[uuid.UUID]: ...
    async def audit(
        self,
        tenant_id: uuid.UUID,
        after: Cursor | None,
        limit: int,
        kinds: Collection[str] | None,
        document_id: uuid.UUID | None,
        user_id: uuid.UUID | None,
    ) -> list[AuditRow]: ...
    async def stale(
        self, state: ReviewState, updated_before: datetime, limit: int
    ) -> list[Review]: ...
    async def uncleared(self, limit: int) -> list[Review]: ...
    async def released_after(self, after: uuid.UUID | None, limit: int) -> list[Review]: ...


class SqlPrivacyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    def add(self, *rows: Row) -> None:
        self._s.add_all(rows)

    async def commit(self) -> None:
        await self._s.commit()

    async def rollback(self) -> None:
        await self._s.rollback()

    async def seed_categories(self, rows: Sequence[dict[str, Any]]) -> None:
        await self._s.execute(insert(Category).values(list(rows)).on_conflict_do_nothing())

    async def categories(self, tenant_id: uuid.UUID) -> list[Category]:
        q = select(Category).where(Category.tenant_id == tenant_id).order_by(Category.name)
        return list(await self._s.scalars(q))

    async def lock_policy(self, tenant_id: uuid.UUID | None, level: Level) -> None:
        """Two people saving at the same moment get two versions, or one a conflict."""
        await self._s.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"pii:{tenant_id}:{level}", 0)))
        )

    async def share_policies(self, tenant_id: uuid.UUID) -> None:
        """Waits for a policy that is being saved and holds back the next one, so an evaluation
        cannot finish under a policy that is already replaced (FR-PII-21). Take it before a
        review is locked: `save_policy` locks in the same order."""
        for scope, level in (
            (None, Level.PLATFORM),
            (tenant_id, Level.ORGANISATION),
            (tenant_id, Level.CATEGORY),
        ):
            key = func.hashtextextended(f"pii:{scope}:{level}", 0)
            await self._s.execute(select(func.pg_advisory_xact_lock_shared(key)))

    async def policies(
        self, tenant_id: uuid.UUID | None, level: Level, category_id: uuid.UUID | None
    ) -> list[Policy]:
        q = (
            select(Policy)
            .where(
                Policy.tenant_id.is_not_distinct_from(tenant_id),
                Policy.level == level.value,
                Policy.category_id.is_not_distinct_from(category_id),
            )
            .order_by(Policy.version.desc())
        )
        return list(await self._s.scalars(q))

    async def policy(
        self,
        tenant_id: uuid.UUID | None,
        level: Level,
        category_id: uuid.UUID | None,
        version: int | None = None,
    ) -> Policy | None:
        """The newest one, or a given version."""
        q = select(Policy).where(
            Policy.tenant_id.is_not_distinct_from(tenant_id),
            Policy.level == level.value,
            Policy.category_id.is_not_distinct_from(category_id),
        )
        if version is not None:
            q = q.where(Policy.version == version)
        found: Policy | None = await self._s.scalar(q.order_by(Policy.version.desc()).limit(1))
        return found

    async def review(
        self, review_id: uuid.UUID, tenant_id: uuid.UUID | None = None, lock: bool = False
    ) -> Review | None:
        q = select(Review).where(Review.id == review_id)
        if tenant_id is not None:
            q = q.where(Review.tenant_id == tenant_id)
        if lock:
            # The row as it is now, not as this session read it before the lock.
            q = q.with_for_update().execution_options(populate_existing=True)
        found: Review | None = await self._s.scalar(q)
        return found

    async def review_of(self, version_id: uuid.UUID) -> Review | None:
        found: Review | None = await self._s.scalar(
            select(Review).where(Review.version_id == version_id)
        )
        return found

    async def reviews(
        self,
        tenant_id: uuid.UUID | None,
        states: Collection[ReviewState] | None = None,
        version_ids: Collection[uuid.UUID] | None = None,
        document_ids: Collection[uuid.UUID] | None = None,
    ) -> list[Review]:
        q = select(Review).order_by(Review.created_at.desc(), Review.id)
        if tenant_id is not None:
            q = q.where(Review.tenant_id == tenant_id)
        if states is not None:
            q = q.where(Review.state.in_([s.value for s in states]))
        if version_ids is not None:
            q = q.where(Review.version_id.in_(version_ids))
        if document_ids is not None:
            q = q.where(Review.document_id.in_(document_ids))
        return list(await self._s.scalars(q))

    async def requests(self, review_ids: Collection[uuid.UUID]) -> list[ReviewRequest]:
        q = (
            select(ReviewRequest)
            .where(ReviewRequest.review_id.in_(review_ids))
            .order_by(ReviewRequest.requested_at, ReviewRequest.id)
        )
        return list(await self._s.scalars(q))

    async def request(self, request_id: uuid.UUID, review_id: uuid.UUID) -> ReviewRequest | None:
        found: ReviewRequest | None = await self._s.scalar(
            select(ReviewRequest).where(
                ReviewRequest.id == request_id, ReviewRequest.review_id == review_id
            )
        )
        return found

    async def replace_counts(self, review_id: uuid.UUID, rows: Sequence[ReviewCount]) -> None:
        await self._s.execute(delete(ReviewCount).where(ReviewCount.review_id == review_id))
        self._s.add_all(rows)

    async def counts(self, review_ids: Collection[uuid.UUID]) -> list[ReviewCount]:
        q = select(ReviewCount).where(ReviewCount.review_id.in_(review_ids))
        return list(await self._s.scalars(q))

    async def viewed_since(self, review_id: uuid.UUID, user_id: uuid.UUID, since: datetime) -> bool:
        q = select(AuditRow.id).where(
            AuditRow.review_id == review_id,
            AuditRow.user_id == user_id,
            AuditRow.kind == "viewed",
            AuditRow.at >= since,
        )
        return await self._s.scalar(q.limit(1)) is not None

    async def viewed(self, review_ids: Collection[uuid.UUID], user_id: uuid.UUID) -> set[uuid.UUID]:
        q = select(AuditRow.review_id).distinct()
        q = q.where(
            AuditRow.review_id.in_(review_ids),
            AuditRow.user_id == user_id,
            AuditRow.kind == "viewed",
        )
        return {i for i in await self._s.scalars(q) if i is not None}

    async def audit(
        self,
        tenant_id: uuid.UUID,
        after: Cursor | None,
        limit: int,
        kinds: Collection[str] | None,
        document_id: uuid.UUID | None,
        user_id: uuid.UUID | None,
    ) -> list[AuditRow]:
        q = select(AuditRow).where(AuditRow.tenant_id == tenant_id)
        if kinds:
            q = q.where(AuditRow.kind.in_(kinds))
        if document_id is not None:
            q = q.where(AuditRow.document_id == document_id)
        if user_id is not None:
            q = q.where(AuditRow.user_id == user_id)
        if after is not None:
            q = q.where(tuple_(AuditRow.at, AuditRow.id) < tuple_(*after))
        q = q.order_by(AuditRow.at.desc(), AuditRow.id.desc()).limit(limit)
        return list(await self._s.scalars(q))

    async def stale(self, state: ReviewState, updated_before: datetime, limit: int) -> list[Review]:
        q = (
            select(Review)
            .where(Review.state == state.value, Review.updated_at < updated_before)
            .order_by(Review.updated_at)
            .limit(limit)
        )
        return list(await self._s.scalars(q))

    async def uncleared(self, limit: int) -> list[Review]:
        q = (
            select(Review)
            .where(Review.state == ReviewState.REJECTED.value, Review.cleared.is_(False))
            .order_by(Review.updated_at)
            .limit(limit)
        )
        return list(await self._s.scalars(q))

    async def released_after(self, after: uuid.UUID | None, limit: int) -> list[Review]:
        q = select(Review).where(
            Review.state == ReviewState.RELEASED.value, Review.cleared.is_(False)
        )
        if after is not None:
            q = q.where(Review.id > after)
        return list(await self._s.scalars(q.order_by(Review.id).limit(limit)))
