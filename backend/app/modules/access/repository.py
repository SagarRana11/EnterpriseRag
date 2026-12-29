"""Persistence for the access module. Internal: other modules use access.service. Every read is
tenant-scoped."""

import uuid
from typing import Protocol

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.access.models import Department, Membership


class DuplicateSlugError(Exception):
    """Slug already used in the tenant."""


class AccessRepository(Protocol):
    async def departments(self, tenant_id: uuid.UUID) -> list[Department]: ...
    async def department(
        self, tenant_id: uuid.UUID, department_id: uuid.UUID
    ) -> Department | None: ...
    async def add_department(self, department: Department) -> None: ...
    async def delete_department(self, department: Department) -> None: ...
    async def memberships_of(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> list[Membership]: ...
    async def members(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> list[Membership]: ...
    async def membership(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, department_id: uuid.UUID
    ) -> Membership | None: ...
    async def add_membership(self, membership: Membership) -> None: ...
    async def delete_membership(self, membership: Membership) -> None: ...
    async def commit(self) -> None: ...


class SqlAccessRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def departments(self, tenant_id: uuid.UUID) -> list[Department]:
        q = select(Department).where(Department.tenant_id == tenant_id).order_by(Department.name)
        return list(await self._s.scalars(q))

    async def department(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> Department | None:
        q = select(Department).where(
            Department.tenant_id == tenant_id, Department.id == department_id
        )
        return (await self._s.scalars(q)).one_or_none()

    async def add_department(self, department: Department) -> None:
        self._s.add(department)
        try:
            await self._s.flush()
        except IntegrityError as exc:
            await self._s.rollback()
            raise DuplicateSlugError from exc

    async def delete_department(self, department: Department) -> None:
        # Memberships go with it (ON DELETE CASCADE).
        await self._s.execute(delete(Department).where(Department.id == department.id))

    async def memberships_of(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> list[Membership]:
        q = (
            select(Membership)
            .where(Membership.tenant_id == tenant_id, Membership.user_id == user_id)
            .order_by(Membership.created_at, Membership.id)
        )
        return list(await self._s.scalars(q))

    async def members(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> list[Membership]:
        q = (
            select(Membership)
            .where(Membership.tenant_id == tenant_id, Membership.department_id == department_id)
            .order_by(Membership.created_at, Membership.id)
        )
        return list(await self._s.scalars(q))

    async def membership(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, department_id: uuid.UUID
    ) -> Membership | None:
        q = select(Membership).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.department_id == department_id,
        )
        return (await self._s.scalars(q)).one_or_none()

    async def add_membership(self, membership: Membership) -> None:
        self._s.add(membership)
        await self._s.flush()

    async def delete_membership(self, membership: Membership) -> None:
        await self._s.delete(membership)

    async def commit(self) -> None:
        await self._s.commit()
