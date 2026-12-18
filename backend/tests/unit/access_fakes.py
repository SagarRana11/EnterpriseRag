"""In-memory fakes for the access module's ports and repository (spec 013)."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from app.modules.access.models import Department, Membership
from app.modules.access.repository import DuplicateSlugError
from app.modules.access.schemas import DepartmentRole, org_wide_id, unassigned_id
from app.modules.access.service import AccessService
from app.modules.auth.schemas import CurrentUser

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")


def user(role: str = "user", tenant_id: uuid.UUID = TENANT) -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        role=role,
        tenant_id=tenant_id,
        must_change_password=False,
    )


class FakeAccessRepo:
    def __init__(self) -> None:
        self.depts: dict[uuid.UUID, Department] = {}
        self.members_by_id: dict[uuid.UUID, Membership] = {}

    async def departments(self, tenant_id: uuid.UUID) -> list[Department]:
        return sorted(
            (d for d in self.depts.values() if d.tenant_id == tenant_id), key=lambda d: d.name
        )

    async def department(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> Department | None:
        d = self.depts.get(department_id)
        return d if d is not None and d.tenant_id == tenant_id else None

    async def add_department(self, department: Department) -> None:
        if any(
            (d.tenant_id, d.slug) == (department.tenant_id, department.slug)
            for d in self.depts.values()
        ):
            raise DuplicateSlugError
        self.depts[department.id] = department

    async def delete_department(self, department: Department) -> None:
        del self.depts[department.id]
        self.members_by_id = {
            k: m for k, m in self.members_by_id.items() if m.department_id != department.id
        }

    async def memberships_of(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> list[Membership]:
        return [
            m
            for m in self.members_by_id.values()
            if (m.tenant_id, m.user_id) == (tenant_id, user_id)
        ]

    async def members(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> list[Membership]:
        return [
            m
            for m in self.members_by_id.values()
            if (m.tenant_id, m.department_id) == (tenant_id, department_id)
        ]

    async def membership(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, department_id: uuid.UUID
    ) -> Membership | None:
        for m in self.members_by_id.values():
            if (m.tenant_id, m.user_id, m.department_id) == (tenant_id, user_id, department_id):
                return m
        return None

    async def add_membership(self, membership: Membership) -> None:
        membership.id = membership.id or uuid.uuid4()
        self.members_by_id[membership.id] = membership

    async def delete_membership(self, membership: Membership) -> None:
        del self.members_by_id[membership.id]

    async def commit(self) -> None:
        return None


class FakeProvisioner:
    def __init__(self) -> None:
        self.ready: set[uuid.UUID] = set()
        self.dropped: list[uuid.UUID] = []
        self.fail = False

    async def ensure(self, department_id: uuid.UUID) -> None:
        if self.fail:
            raise RuntimeError("qdrant down")
        self.ready.add(department_id)

    async def drop(self, department_id: uuid.UUID) -> None:
        self.dropped.append(department_id)
        self.ready.discard(department_id)


class FakePurger:
    def __init__(self) -> None:
        self.purged: list[uuid.UUID] = []

    async def purge_department(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        self.purged.append(department_id)


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def record(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        kind: str,
        reason: str,
        refs: dict[str, Any],
        denied: bool = False,
    ) -> None:
        self.events.append(
            {"user_id": user_id, "kind": kind, "reason": reason, "refs": refs, "denied": denied}
        )

    def kinds(self) -> list[str]:
        return [e["kind"] for e in self.events]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class AccessWorld:
    """A wired `AccessService` over fakes, with the two system departments and helpers to add
    departments and members directly (as the tables would hold them)."""

    def __init__(self, tenant_id: uuid.UUID = TENANT) -> None:
        self.tenant = tenant_id
        self.repo = FakeAccessRepo()
        self.provisioner = FakeProvisioner()
        self.purger = FakePurger()
        self.audit = FakeAudit()
        self.clock = Clock()

        @asynccontextmanager
        async def repos() -> AsyncIterator[FakeAccessRepo]:
            yield self.repo

        self.service = AccessService(
            repos=repos,
            provisioner=self.provisioner,
            purger=self.purger,
            audit=self.audit,
            clock=self.clock,
        )
        self.org = self.dept("Org-wide", kind="org_wide", dept_id=org_wide_id(tenant_id))
        self.unassigned = self.dept(
            "Unassigned", kind="unassigned", dept_id=unassigned_id(tenant_id)
        )

    def dept(
        self,
        name: str,
        kind: str = "normal",
        status: str = "active",
        dept_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        d = Department(
            id=dept_id or uuid.uuid4(),
            tenant_id=self.tenant,
            slug=name.lower().replace(" ", "-"),
            name=name,
            kind=kind,
            status=status,
        )
        self.repo.depts[d.id] = d
        return d.id

    def member(self, who: CurrentUser, department_id: uuid.UUID, role: str) -> CurrentUser:
        m = Membership(
            id=uuid.uuid4(),
            tenant_id=who.tenant_id,
            user_id=who.id,
            department_id=department_id,
            role=DepartmentRole(role).value,
        )
        self.repo.members_by_id[m.id] = m
        return who
