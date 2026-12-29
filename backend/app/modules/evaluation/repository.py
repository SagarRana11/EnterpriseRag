"""Persistence for the evaluation module. Internal: other modules use evaluation.service. Every
read is tenant-scoped through the set or run it starts from."""

import uuid
from datetime import datetime
from typing import Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.evaluation.models import (
    Draft,
    EvalResult,
    EvalRun,
    Feedback,
    GoldenItem,
    GoldenSet,
    OnlineScore,
    SweepMark,
)
from app.modules.evaluation.schemas import RunStatus


class EvaluationRepository(Protocol):
    async def latest_version(self, tenant_id: uuid.UUID, name: str) -> int | None: ...
    async def find_set(
        self, tenant_id: uuid.UUID, name: str, version: int | None
    ) -> GoldenSet | None: ...
    async def get_set(self, tenant_id: uuid.UUID, set_id: uuid.UUID) -> GoldenSet | None: ...
    async def add_set(self, golden: GoldenSet, items: list[GoldenItem]) -> None: ...
    async def sets(self, tenant_id: uuid.UUID) -> list[tuple[GoldenSet, int]]: ...
    async def items(self, set_id: uuid.UUID) -> list[GoldenItem]: ...
    async def add_run(self, run: EvalRun) -> None: ...
    async def get_run(self, tenant_id: uuid.UUID, run_id: uuid.UUID) -> EvalRun | None: ...
    async def runs(self, tenant_id: uuid.UUID, limit: int) -> list[tuple[EvalRun, GoldenSet]]: ...
    async def unfinished_runs(self, before: datetime) -> list[EvalRun]: ...
    async def results(self, run_id: uuid.UUID) -> list[EvalResult]: ...
    async def add_result(self, result: EvalResult) -> None: ...
    async def feedback(self, user_id: uuid.UUID, message_id: uuid.UUID) -> Feedback | None: ...
    async def message_feedback(self, message_id: uuid.UUID) -> list[Feedback]: ...
    async def recent_feedback(
        self, tenant_id: uuid.UUID, rating: int, limit: int
    ) -> list[Feedback]: ...
    async def promoted(self, tenant_id: uuid.UUID, message_ids: list[uuid.UUID]) -> set[str]: ...
    async def add(self, row: Feedback | Draft | OnlineScore) -> None: ...
    async def drafts(
        self, tenant_id: uuid.UUID, status: str | None, department_ids: list[uuid.UUID] | None
    ) -> list[Draft]: ...
    async def get_draft(self, tenant_id: uuid.UUID, draft_id: uuid.UUID) -> Draft | None: ...
    async def online_scored(self, message_ids: list[uuid.UUID]) -> set[uuid.UUID]: ...
    async def online_means(self, since: datetime) -> dict[str, float | None]: ...
    async def get_mark(self, name: str) -> datetime | None: ...
    async def set_mark(self, name: str, mark: datetime) -> None: ...
    async def forget_messages(self, message_ids: list[uuid.UUID]) -> int: ...
    async def commit(self) -> None: ...


class SqlEvaluationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def latest_version(self, tenant_id: uuid.UUID, name: str) -> int | None:
        q = select(func.max(GoldenSet.version)).where(
            GoldenSet.tenant_id == tenant_id, GoldenSet.name == name
        )
        return await self._s.scalar(q)

    async def find_set(
        self, tenant_id: uuid.UUID, name: str, version: int | None
    ) -> GoldenSet | None:
        q = select(GoldenSet).where(GoldenSet.tenant_id == tenant_id, GoldenSet.name == name)
        q = (
            q.where(GoldenSet.version == version)
            if version
            else q.order_by(GoldenSet.version.desc())
        )
        return (await self._s.scalars(q.limit(1))).one_or_none()

    async def get_set(self, tenant_id: uuid.UUID, set_id: uuid.UUID) -> GoldenSet | None:
        q = select(GoldenSet).where(GoldenSet.tenant_id == tenant_id, GoldenSet.id == set_id)
        return (await self._s.scalars(q)).one_or_none()

    async def add_set(self, golden: GoldenSet, items: list[GoldenItem]) -> None:
        self._s.add(golden)
        await self._s.flush()
        for item in items:
            item.set_id = golden.id
        self._s.add_all(items)
        await self._s.flush()

    async def sets(self, tenant_id: uuid.UUID) -> list[tuple[GoldenSet, int]]:
        q = (
            select(GoldenSet, func.count(GoldenItem.id))
            .outerjoin(GoldenItem, GoldenItem.set_id == GoldenSet.id)
            .where(GoldenSet.tenant_id == tenant_id)
            .group_by(GoldenSet.id)
            .order_by(GoldenSet.name, GoldenSet.version)
        )
        return [(s, n) for s, n in (await self._s.execute(q)).all()]

    async def items(self, set_id: uuid.UUID) -> list[GoldenItem]:
        q = select(GoldenItem).where(GoldenItem.set_id == set_id).order_by(GoldenItem.position)
        return list(await self._s.scalars(q))

    async def add_run(self, run: EvalRun) -> None:
        self._s.add(run)
        await self._s.flush()

    async def get_run(self, tenant_id: uuid.UUID, run_id: uuid.UUID) -> EvalRun | None:
        q = select(EvalRun).where(EvalRun.tenant_id == tenant_id, EvalRun.id == run_id)
        return (await self._s.scalars(q)).one_or_none()

    async def runs(self, tenant_id: uuid.UUID, limit: int) -> list[tuple[EvalRun, GoldenSet]]:
        q = (
            select(EvalRun, GoldenSet)
            .join(GoldenSet, GoldenSet.id == EvalRun.golden_set_id)
            .where(EvalRun.tenant_id == tenant_id)
            .order_by(EvalRun.created_at.desc(), EvalRun.id)
            .limit(limit)
        )
        return [(r, g) for r, g in (await self._s.execute(q)).all()]

    async def unfinished_runs(self, before: datetime) -> list[EvalRun]:
        """All tenants, for the worker's sweep; always the stored state, never a cached row."""
        q = (
            select(EvalRun)
            .where(
                EvalRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING]),
                EvalRun.created_at < before,
            )
            .order_by(EvalRun.created_at)
            .execution_options(populate_existing=True)
        )
        return list(await self._s.scalars(q))

    async def results(self, run_id: uuid.UUID) -> list[EvalResult]:
        q = select(EvalResult).where(EvalResult.run_id == run_id).order_by(EvalResult.created_at)
        return list(await self._s.scalars(q))

    async def add_result(self, result: EvalResult) -> None:
        self._s.add(result)
        await self._s.flush()

    async def commit(self) -> None:
        await self._s.commit()

    async def feedback(self, user_id: uuid.UUID, message_id: uuid.UUID) -> Feedback | None:
        q = select(Feedback).where(Feedback.user_id == user_id, Feedback.message_id == message_id)
        return (await self._s.scalars(q)).one_or_none()

    async def message_feedback(self, message_id: uuid.UUID) -> list[Feedback]:
        return list(
            await self._s.scalars(select(Feedback).where(Feedback.message_id == message_id))
        )

    async def recent_feedback(
        self, tenant_id: uuid.UUID, rating: int, limit: int
    ) -> list[Feedback]:
        q = (
            select(Feedback)
            .where(Feedback.tenant_id == tenant_id, Feedback.rating == rating)
            .order_by(Feedback.updated_at.desc())
            .limit(limit)
        )
        return list(await self._s.scalars(q))

    async def promoted(self, tenant_id: uuid.UUID, message_ids: list[uuid.UUID]) -> set[str]:
        """The given messages that already have a draft, as `source_ref` strings."""
        if not message_ids:
            return set()
        q = select(Draft.source_ref).where(
            Draft.tenant_id == tenant_id,
            Draft.source == "feedback",
            Draft.source_ref.in_([str(m) for m in message_ids]),
        )
        return {ref for ref in await self._s.scalars(q) if ref}

    async def add(self, row: Feedback | Draft | OnlineScore) -> None:
        self._s.add(row)
        await self._s.flush()

    async def drafts(
        self, tenant_id: uuid.UUID, status: str | None, department_ids: list[uuid.UUID] | None
    ) -> list[Draft]:
        q = select(Draft).where(Draft.tenant_id == tenant_id)
        if status:
            q = q.where(Draft.status == status)
        if department_ids is not None:
            q = q.where(Draft.department_id.in_(department_ids))
        return list(await self._s.scalars(q.order_by(Draft.created_at).limit(500)))

    async def get_draft(self, tenant_id: uuid.UUID, draft_id: uuid.UUID) -> Draft | None:
        q = select(Draft).where(Draft.tenant_id == tenant_id, Draft.id == draft_id)
        return (await self._s.scalars(q)).one_or_none()

    async def online_scored(self, message_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        if not message_ids:
            return set()
        q = select(OnlineScore.message_id).where(OnlineScore.message_id.in_(message_ids))
        return set(await self._s.scalars(q))

    async def forget_messages(self, message_ids: list[uuid.UUID]) -> int:
        n = 0
        for q in (
            delete(Feedback).where(Feedback.message_id.in_(message_ids)).returning(Feedback.id),
            delete(OnlineScore)
            .where(OnlineScore.message_id.in_(message_ids))
            .returning(OnlineScore.message_id),
            delete(Draft)
            .where(
                Draft.source == "feedback",
                Draft.source_ref.in_([str(m) for m in message_ids]),
                Draft.status != "approved",
            )
            .returning(Draft.id),
        ):
            n += len(list(await self._s.scalars(q)))
        return n

    async def online_means(self, since: datetime) -> dict[str, float | None]:
        q = select(
            func.avg(OnlineScore.faithfulness), func.avg(OnlineScore.citation_validity)
        ).where(OnlineScore.created_at >= since)
        faith, valid = (await self._s.execute(q)).one()
        return {
            "faithfulness": float(faith) if faith is not None else None,
            "citation_validity": float(valid) if valid is not None else None,
        }

    async def get_mark(self, name: str) -> datetime | None:
        row = await self._s.get(SweepMark, name)
        return row.mark if row else None

    async def set_mark(self, name: str, mark: datetime) -> None:
        row = await self._s.get(SweepMark, name)
        if row is None:
            self._s.add(SweepMark(name=name, mark=mark))
        else:
            row.mark = mark
        await self._s.flush()
