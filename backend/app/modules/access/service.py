"""Public service interface of the access module (spec 013, FR-ACC-01). Other modules import
only this file and `schemas`. Role permissions are Casbin policies (FR-ACC-20, D-0128); this
file is the only caller of the enforcer. Deny by default (NFR-ACC-02)."""

import hashlib
import json
import logging
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import casbin  # type: ignore[import-untyped]
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.access import telemetry
from app.modules.access.models import Department, Membership
from app.modules.access.repository import (
    AccessRepository,
    DuplicateSlugError,
    SqlAccessRepository,
)
from app.modules.access.schemas import (
    AccessRule,
    Classification,
    DepartmentIn,
    DepartmentKind,
    DepartmentOut,
    DepartmentRole,
    DepartmentStatus,
    MembershipOut,
    MeOut,
    MyDepartment,
    PurgeRequested,
    RequestedDepartments,
    Scope,
    ScopeEntry,
    org_wide_id,
    unassigned_id,
)
from app.modules.auth.schemas import CurrentUser

log = logging.getLogger(__name__)

_POLICY_DIR = Path(__file__).parent / "policy"
DEFAULT_SEED = Path(__file__).parent / "seeds" / "finance.json"
SUPER_ADMIN = "super_admin"
ORG_READER = "org_reader"
# FR-ACC-04: the global auth role that maps to Super Admin.
SUPER_ADMIN_AUTH_ROLE = "admin"
PURGE_TOKEN_TTL_S = 600


class AccessDenied(Exception):  # noqa: N818  # answered as 403
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NotFoundError(LookupError):
    pass


class ConflictError(Exception):
    pass


class CollectionProvisioner(Protocol):
    """Port owned by access (MD-4), implemented by chunking, which owns the collections."""

    async def ensure(self, department_id: uuid.UUID) -> None: ...
    async def drop(self, department_id: uuid.UUID) -> None: ...


class DocumentPurger(Protocol):
    """Port implemented by ingestion: removes a purged department from its documents and
    deletes documents that belonged to it alone (FR-ACC-16)."""

    async def purge_department(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None: ...


class AuditSink(Protocol):
    """Port implemented by guardrails' security events (FR-ACC-18). No document text."""

    async def record(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        kind: str,
        reason: str,
        refs: dict[str, Any],
        denied: bool = False,
    ) -> None: ...


RepoFactory = Callable[[], AbstractAsyncContextManager[AccessRepository]]


def sql_repo_factory(sessions: async_sessionmaker[AsyncSession]) -> RepoFactory:
    @asynccontextmanager
    async def open_repo() -> AsyncIterator[AccessRepository]:
        async with sessions() as session:
            yield SqlAccessRepository(session)

    return open_repo


@dataclass(frozen=True)
class _Dept:
    id: uuid.UUID
    slug: str
    name: str
    kind: str
    status: str


class AccessService:
    def __init__(
        self,
        repos: RepoFactory,
        provisioner: CollectionProvisioner,
        purger: DocumentPurger,
        audit: AuditSink,
        cache_ttl_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._repos = repos
        self._provisioner = provisioner
        self._purger = purger
        self._audit = audit
        # FR-ACC-06 / NFR-ACC-03: entries never outlive 30 s.
        self._ttl = min(cache_ttl_s, 30.0)
        self._clock = clock
        self._enforcer = casbin.Enforcer(
            str(_POLICY_DIR / "model.conf"), str(_POLICY_DIR / "policy.csv")
        )
        self._members: dict[tuple[uuid.UUID, uuid.UUID], tuple[float, dict[uuid.UUID, str]]] = {}
        self._depts: dict[uuid.UUID, tuple[float, dict[uuid.UUID, _Dept]]] = {}

    # --- Permission checks (FR-ACC-20) --------------------------------------------------------
    def _can(self, role: str | None, obj: str, act: str) -> bool:
        return role is not None and bool(self._enforcer.enforce(role, obj, act))

    def _readable(self, role: str) -> tuple[Classification, ...]:
        return tuple(c for c in Classification if self._can(role, f"document:{c.value}", "read"))

    @staticmethod
    def is_super_admin(user: CurrentUser) -> bool:
        return user.role == SUPER_ADMIN_AUTH_ROLE

    # --- Cached reads (FR-ACC-06) -------------------------------------------------------------
    async def _departments(self, tenant_id: uuid.UUID) -> dict[uuid.UUID, _Dept]:
        hit = self._depts.get(tenant_id)
        if hit is not None and self._clock() - hit[0] < self._ttl:
            return hit[1]
        async with self._repos() as repo:
            rows = await repo.departments(tenant_id)
        depts = {d.id: _Dept(d.id, d.slug, d.name, d.kind, d.status) for d in rows}
        self._depts[tenant_id] = (self._clock(), depts)
        return depts

    async def _roles(self, user: CurrentUser) -> dict[uuid.UUID, str]:
        """Role per active normal department the user is a member of."""
        key = (user.tenant_id, user.id)
        hit = self._members.get(key)
        if hit is not None and self._clock() - hit[0] < self._ttl:
            roles = hit[1]
        else:
            async with self._repos() as repo:
                rows = await repo.memberships_of(user.tenant_id, user.id)
            roles = {m.department_id: m.role for m in rows}
            self._members[key] = (self._clock(), roles)
        depts = await self._departments(user.tenant_id)
        return {
            d: r
            for d, r in roles.items()
            if d in depts
            and depts[d].status == DepartmentStatus.ACTIVE
            and depts[d].kind == DepartmentKind.NORMAL
        }

    def _forget(self, tenant_id: uuid.UUID, user_id: uuid.UUID | None = None) -> None:
        self._depts.pop(tenant_id, None)
        if user_id is None:
            for key in [k for k in self._members if k[0] == tenant_id]:
                del self._members[key]
        else:
            self._members.pop((tenant_id, user_id), None)

    # --- Scope (FR-ACC-05) --------------------------------------------------------------------
    async def _visible(self, user: CurrentUser) -> dict[uuid.UUID, tuple[Classification, ...]]:
        """Every department the user may search, with the classifications visible in each."""
        depts = await self._departments(user.tenant_id)
        active = {i for i, d in depts.items() if d.status == DepartmentStatus.ACTIVE}
        if self.is_super_admin(user):
            return {i: self._readable(SUPER_ADMIN) for i in active}
        out = {d: self._readable(r) for d, r in (await self._roles(user)).items()}
        org = org_wide_id(user.tenant_id)
        if org in active:
            out[org] = self._readable(ORG_READER)  # BR-ACC-01: Org-wide is public only
        return out

    async def reach(self, user: CurrentUser) -> Scope:
        """Everything the caller may read, for permission checks and lists. Not a search:
        nothing is audited. Searches go through `resolve_scope`."""
        visible = await self._visible(user)
        return Scope(
            entries=tuple(
                ScopeEntry(department_id=d, classifications=c) for d, c in visible.items()
            )
        )

    async def resolve_scope(
        self, user: CurrentUser, requested: RequestedDepartments = None
    ) -> Scope:
        """`None`: own departments plus Org-wide, for a Super Admin too (FR-ACC-05, D-0130).
        A list narrows the caller's reach; Org-wide stays included. `"all"` is Super Admin
        only. A department outside the caller's reach raises `AccessDenied` (never silently
        dropped)."""
        visible = await self._visible(user)
        super_admin = self.is_super_admin(user)
        org = org_wide_id(user.tenant_id)
        if requested == "all":
            if not super_admin:
                await self._deny(user, "scope_all", {})
                raise AccessDenied("all departments is Super Admin only")
            chosen = list(visible)
        elif requested is None:
            own = await self._roles(user) if super_admin else visible
            mine = [d for d in own if d in visible and d != org]
            chosen = [*mine, *([org] if org in visible else [])]
        else:
            outside = [d for d in requested if d not in visible]
            if outside:
                await self._deny(user, "scope_department", {"departments": _ids(outside)})
                raise AccessDenied("department outside your access")
            chosen = list(dict.fromkeys([*requested, *([org] if org in visible else [])]))
        scope = Scope(
            entries=tuple(ScopeEntry(department_id=d, classifications=visible[d]) for d in chosen),
            # BR-ACC-04: a Super Admin who asks for "all" or names departments searches across
            # them; the default stays inside own departments and Org-wide.
            cross_department=super_admin and requested is not None and len(chosen) > 0,
        )
        telemetry.SCOPE_DEPARTMENTS.observe(len(scope.entries))
        if scope.cross_department:
            await self._record(
                user.tenant_id,
                user.id,
                "cross_department_search",
                "all" if requested == "all" else "chosen",
                {"departments": _ids(chosen)},
            )
        return scope

    async def resolve_search_scope(
        self, user: CurrentUser, requested: RequestedDepartments = None
    ) -> Scope:
        """D-0194: the search page shows raw passages, so a member searches only departments they
        administer, plus Org-wide; a department where they are just a viewer is chat only."""
        if self.is_super_admin(user):
            return await self.resolve_scope(user, requested)
        managed = [
            d for d, r in (await self._roles(user)).items() if self._can(r, "document", "manage")
        ]
        if not managed:
            await self._deny(user, "search", {})
            raise AccessDenied("search is for department admins")
        if isinstance(requested, list):
            allowed = {*managed, org_wide_id(user.tenant_id)}
            if outside := [d for d in requested if d not in allowed]:
                await self._deny(user, "scope_department", {"departments": _ids(outside)})
                raise AccessDenied("department outside your administration")
        return await self.resolve_scope(user, managed if requested is None else requested)

    # --- Documents (FR-ACC-08, FR-ACC-19) -----------------------------------------------------
    async def can_tag(
        self, user: CurrentUser, department_ids: Sequence[uuid.UUID], classification: Classification
    ) -> None:
        """Raises `AccessDenied` unless the user may put a document with this classification
        into every one of these departments."""
        if not department_ids:
            raise AccessDenied("at least one department is required")
        depts = await self._departments(user.tenant_id)
        roles = await self._roles(user)
        super_admin = self.is_super_admin(user)
        for dept_id in department_ids:
            dept = depts.get(dept_id)
            ok = dept is not None and dept.status == DepartmentStatus.ACTIVE
            if ok and dept is not None and dept.kind != DepartmentKind.NORMAL:
                # System departments: Super Admin only; Org-wide holds public content only.
                ok = super_admin and (
                    dept.kind != DepartmentKind.ORG_WIDE or classification == Classification.PUBLIC
                )
            elif ok:
                role = SUPER_ADMIN if super_admin else roles.get(dept_id)
                ok = self._can(role, f"document:{classification.value}", "tag")
            if not ok:
                await self._deny(
                    user,
                    "tag",
                    {"departments": _ids(department_ids), "classification": classification.value},
                )
                raise AccessDenied("not allowed to tag these departments or classification")

    async def can_read_document(
        self, user: CurrentUser, department_ids: Sequence[uuid.UUID], classification: str
    ) -> bool:
        scope = await self.reach(user)
        return scope.allows(list(department_ids), classification)

    async def can_manage_document(
        self, user: CurrentUser, department_ids: Sequence[uuid.UUID]
    ) -> bool:
        """Super Admin, or Dept Admin of every department the document belongs to."""
        if self.is_super_admin(user):
            return True
        roles = await self._roles(user)
        return bool(department_ids) and all(
            self._can(roles.get(d), "document", "manage") for d in department_ids
        )

    async def can_review_own(self, user: CurrentUser, department_ids: Sequence[uuid.UUID]) -> bool:
        """FR-PII-15: an uploader keeps the review of their document while they still hold an
        uploading role in one of its departments."""
        if self.is_super_admin(user):
            return True
        roles = await self._roles(user)
        return any(self._can(roles.get(d), "review", "own") for d in department_ids)

    def can_manage_policies(self, user: CurrentUser, *, platform: bool = False) -> bool:
        """BR-PII-08: until spec 022 both levels belong to the admin role."""
        role = SUPER_ADMIN if self.is_super_admin(user) else None
        return self._can(role, "platform_policy" if platform else "policy", "manage")

    # --- Me (FR-ACC-21) -----------------------------------------------------------------------
    async def me(self, user: CurrentUser) -> MeOut:
        depts = await self._departments(user.tenant_id)
        visible = await self._visible(user)
        roles = await self._roles(user)
        super_admin = self.is_super_admin(user)
        mine = [
            MyDepartment(
                id=d,
                slug=depts[d].slug,
                name=depts[d].name,
                kind=DepartmentKind(depts[d].kind),
                role=SUPER_ADMIN if super_admin else roles.get(d, ORG_READER),
            )
            for d in visible
        ]
        if super_admin:
            return MeOut(
                super_admin=True,
                departments=mine,
                rules=[AccessRule(action="manage", subject="all")],
            )
        rules = []
        for m in mine:
            for _, obj, act in self._enforcer.get_filtered_policy(0, m.role):
                subject, _, level = obj.partition(":")
                conditions: dict[str, Any] = {"department_id": str(m.id)}
                if level and level != "*":
                    conditions["classification"] = level
                rules.append(
                    AccessRule(action=act, subject=subject.capitalize(), conditions=conditions)
                )
        return MeOut(super_admin=False, departments=mine, rules=rules)

    # --- Departments (FR-ACC-02, FR-ACC-10, FR-ACC-16) ----------------------------------------
    async def list_departments(self, user: CurrentUser) -> list[DepartmentOut]:
        """Super Admin sees every department (any status); others see what they can search."""
        async with self._repos() as repo:
            rows = await repo.departments(user.tenant_id)
        if not self.is_super_admin(user):
            visible = await self._visible(user)
            rows = [d for d in rows if d.id in visible]
        return [DepartmentOut.model_validate(d) for d in rows]

    async def create_department(self, actor: CurrentUser, body: DepartmentIn) -> DepartmentOut:
        self._require_super(actor)
        dept = await self._add(actor.tenant_id, uuid.uuid4(), body.slug, body.name)
        await self._record(
            actor.tenant_id, actor.id, "department_created", body.slug, {"department": str(dept.id)}
        )
        return await self._provision(actor.tenant_id, dept.id)

    async def _add(
        self, tenant_id: uuid.UUID, dept_id: uuid.UUID, slug: str, name: str, kind: str = "normal"
    ) -> Department:
        dept = Department(
            id=dept_id,
            tenant_id=tenant_id,
            slug=slug,
            name=name,
            kind=kind,
            status=DepartmentStatus.PROVISIONING.value,
        )
        async with self._repos() as repo:
            try:
                await repo.add_department(dept)
            except DuplicateSlugError:
                raise ConflictError("slug already used") from None
            await repo.commit()
        self._forget(tenant_id)
        return dept

    async def _provision(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> DepartmentOut:
        """FR-ACC-10: `provisioning` -> `active` once the collection exists. A failure leaves it
        `provisioning` (not searchable) for `provision_pending` to retry."""
        try:
            await self._provisioner.ensure(department_id)
        except Exception as exc:  # noqa: BLE001  # the sweep retries
            log.warning(
                "department provisioning failed id=%s error=%s", department_id, type(exc).__name__
            )
        else:
            async with self._repos() as repo:
                dept = await repo.department(tenant_id, department_id)
                if dept is not None and dept.status == DepartmentStatus.PROVISIONING:
                    dept.status = DepartmentStatus.ACTIVE.value
                    await repo.commit()
            self._forget(tenant_id)
        async with self._repos() as repo:
            row = await repo.department(tenant_id, department_id)
        if row is None:
            raise NotFoundError(department_id)
        return DepartmentOut.model_validate(row)

    async def provision_pending(self, tenant_id: uuid.UUID) -> int:
        """Sweep: retry every department still `provisioning`. Returns how many it tried."""
        async with self._repos() as repo:
            pending = [
                d.id
                for d in await repo.departments(tenant_id)
                if d.status == DepartmentStatus.PROVISIONING
            ]
        for dept_id in pending:
            await self._provision(tenant_id, dept_id)
        return len(pending)

    async def seed(self, tenant_id: uuid.UUID, seed_file: Path = DEFAULT_SEED) -> None:
        """FR-ACC-02: system departments and the config seed, idempotent by id / slug."""
        async with self._repos() as repo:
            existing = await repo.departments(tenant_id)
        ids, slugs = {d.id for d in existing}, {d.slug for d in existing}
        system = [
            (org_wide_id(tenant_id), "org-wide", "Org-wide", DepartmentKind.ORG_WIDE.value),
            (unassigned_id(tenant_id), "unassigned", "Unassigned", DepartmentKind.UNASSIGNED.value),
        ]
        for dept_id, slug, name, kind in system:
            if dept_id not in ids:
                await self._add(tenant_id, dept_id, slug, name, kind)
        for item in json.loads(seed_file.read_text())["departments"]:
            if item["slug"] not in slugs:
                try:
                    # Id fixed by tenant and slug, so every environment and every restart
                    # names the same collection for a seeded department.
                    dept_id = uuid.uuid5(tenant_id, f"department:{item['slug']}")
                    await self._add(tenant_id, dept_id, item["slug"], item["name"])
                except ConflictError:
                    pass  # another replica seeded it
        await self.provision_pending(tenant_id)

    async def rename_department(
        self, actor: CurrentUser, department_id: uuid.UUID, name: str
    ) -> DepartmentOut:
        self._require_super(actor)
        async with self._repos() as repo:
            dept = await self._get(repo, actor.tenant_id, department_id)
            dept.name = name
            await repo.commit()
            out = DepartmentOut.model_validate(dept)
        self._forget(actor.tenant_id)
        return out

    async def archive_department(
        self, actor: CurrentUser, department_id: uuid.UUID
    ) -> DepartmentOut:
        """FR-ACC-16: an archived department leaves every scope; its data stays."""
        self._require_super(actor)
        async with self._repos() as repo:
            dept = await self._get(repo, actor.tenant_id, department_id)
            if dept.kind != DepartmentKind.NORMAL:
                raise ConflictError("system departments cannot be archived")
            dept.status = DepartmentStatus.ARCHIVED.value
            await repo.commit()
            out = DepartmentOut.model_validate(dept)
        self._forget(actor.tenant_id)
        await self._record(
            actor.tenant_id,
            actor.id,
            "department_archived",
            out.slug,
            {"department": str(department_id)},
        )
        return out

    async def request_purge(self, actor: CurrentUser, department_id: uuid.UUID) -> PurgeRequested:
        self._require_super(actor)
        token = secrets.token_urlsafe(24)
        async with self._repos() as repo:
            dept = await self._get(repo, actor.tenant_id, department_id)
            if dept.status != DepartmentStatus.ARCHIVED:
                raise ConflictError("archive the department before purging it")
            dept.purge_token_hash = _hash(token)
            dept.purge_token_expires_at = datetime.now(UTC) + timedelta(seconds=PURGE_TOKEN_TTL_S)
            await repo.commit()
        return PurgeRequested(confirm_token=token, expires_in=PURGE_TOKEN_TTL_S)

    async def confirm_purge(self, actor: CurrentUser, department_id: uuid.UUID, token: str) -> None:
        """FR-ACC-16: hard delete; only with the token from `request_purge`."""
        self._require_super(actor)
        async with self._repos() as repo:
            dept = await self._get(repo, actor.tenant_id, department_id)
            expires = dept.purge_token_expires_at
            if (
                dept.status != DepartmentStatus.ARCHIVED
                or dept.purge_token_hash is None
                or expires is None
                or expires < datetime.now(UTC)
                or not secrets.compare_digest(dept.purge_token_hash, _hash(token))
            ):
                raise ConflictError("purge not confirmed")
            slug = dept.slug
        # Documents first, then vectors, then the row: a failure part-way leaves the department
        # archived (still hidden) and the purge can be confirmed again.
        await self._purger.purge_department(actor.tenant_id, department_id)
        await self._provisioner.drop(department_id)
        async with self._repos() as repo:
            dept = await self._get(repo, actor.tenant_id, department_id)
            await repo.delete_department(dept)
            await repo.commit()
        self._forget(actor.tenant_id)
        await self._record(
            actor.tenant_id, actor.id, "department_purged", slug, {"department": str(department_id)}
        )

    # --- Memberships (FR-ACC-03, FR-ACC-19) ---------------------------------------------------
    async def _require_member_admin(
        self, actor: CurrentUser, department_id: uuid.UUID, role: str | None = None
    ) -> None:
        if self.is_super_admin(actor):
            return
        own = (await self._roles(actor)).get(department_id)
        # Only a Super Admin makes Dept Admins.
        if not self._can(own, "membership", "manage") or role == DepartmentRole.DEPT_ADMIN:
            await self._deny(actor, "membership", {"department": str(department_id)})
            raise AccessDenied("not allowed to manage members of this department")

    async def require_user_lookup(self, actor: CurrentUser) -> None:
        """FR-ULK-03: Super Admin, or Dept Admin of at least one active department."""
        if self.is_super_admin(actor):
            return
        if DepartmentRole.DEPT_ADMIN in (await self._roles(actor)).values():
            return
        await self._deny(actor, "user_lookup", {})
        raise AccessDenied("not allowed to look up users")

    async def list_members(
        self, actor: CurrentUser, department_id: uuid.UUID
    ) -> list[MembershipOut]:
        await self._require_member_admin(actor, department_id)
        async with self._repos() as repo:
            await self._get(repo, actor.tenant_id, department_id)
            rows = await repo.members(actor.tenant_id, department_id)
        return [MembershipOut.model_validate(m) for m in rows]

    async def set_member(
        self,
        actor: CurrentUser,
        department_id: uuid.UUID,
        user_id: uuid.UUID,
        role: DepartmentRole,
    ) -> MembershipOut:
        await self._require_member_admin(actor, department_id, role.value)
        async with self._repos() as repo:
            dept = await self._get(repo, actor.tenant_id, department_id)
            if dept.kind != DepartmentKind.NORMAL:
                raise ConflictError("system departments have no members")
            row = await repo.membership(actor.tenant_id, user_id, department_id)
            if row is None:
                row = Membership(
                    tenant_id=actor.tenant_id,
                    user_id=user_id,
                    department_id=department_id,
                    role=role.value,
                )
                await repo.add_membership(row)
            elif row.role == DepartmentRole.DEPT_ADMIN and not self.is_super_admin(actor):
                raise AccessDenied("only a Super Admin changes a Dept Admin")
            else:
                row.role = role.value
            await repo.commit()
            out = MembershipOut.model_validate(row)
        self._forget(actor.tenant_id, user_id)
        await self._record(
            actor.tenant_id,
            actor.id,
            "membership_changed",
            role.value,
            {"department": str(department_id), "user": str(user_id)},
        )
        return out

    async def remove_member(
        self, actor: CurrentUser, department_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        await self._require_member_admin(actor, department_id)
        async with self._repos() as repo:
            row = await repo.membership(actor.tenant_id, user_id, department_id)
            if row is None:
                raise NotFoundError(user_id)
            if row.role == DepartmentRole.DEPT_ADMIN and not self.is_super_admin(actor):
                raise AccessDenied("only a Super Admin removes a Dept Admin")
            await repo.delete_membership(row)
            await repo.commit()
        self._forget(actor.tenant_id, user_id)
        await self._record(
            actor.tenant_id,
            actor.id,
            "membership_changed",
            "removed",
            {"department": str(department_id), "user": str(user_id)},
        )

    # --- Audit helpers (FR-ACC-18) ------------------------------------------------------------
    async def audit_classification_change(
        self, actor: CurrentUser, document_id: uuid.UUID, classification: str
    ) -> None:
        await self._record(
            actor.tenant_id,
            actor.id,
            "classification_changed",
            classification,
            {"document": str(document_id)},
        )

    async def audit_chat_read(self, actor: CurrentUser, conversation_id: uuid.UUID) -> None:
        await self._record(
            actor.tenant_id,
            actor.id,
            "admin_chat_read",
            "read",
            {"conversation": str(conversation_id)},
        )

    async def _deny(self, user: CurrentUser, what: str, refs: dict[str, Any]) -> None:
        await self._record(user.tenant_id, user.id, "access_denied", what, refs, denied=True)

    async def _record(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        kind: str,
        reason: str,
        refs: dict[str, Any],
        denied: bool = False,
    ) -> None:
        """FR-ACC-18: every audit event is counted, then stored as a security event."""
        telemetry.count(kind, denied)
        await self._audit.record(tenant_id, user_id, kind, reason, refs, denied=denied)

    def _require_super(self, actor: CurrentUser) -> None:
        if not self.is_super_admin(actor):
            raise AccessDenied("Super Admin only")

    @staticmethod
    async def _get(
        repo: AccessRepository, tenant_id: uuid.UUID, department_id: uuid.UUID
    ) -> Department:
        dept = await repo.department(tenant_id, department_id)
        if dept is None:
            raise NotFoundError(department_id)
        return dept


def get_access(request: Request) -> AccessService:
    """FastAPI dependency: the service built once in main.py (MD-5)."""
    svc: AccessService = request.app.state.access_service
    return svc


def _ids(ids: Sequence[uuid.UUID]) -> list[str]:
    return [str(i) for i in ids]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
