"""Public types of the access module (spec 013). Other modules import only this file and
`service`."""

import enum
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class DepartmentRole(enum.StrEnum):
    # FR-ACC-03
    DEPT_ADMIN = "dept_admin"
    CONTRIBUTOR = "contributor"
    VIEWER = "viewer"


class Classification(enum.StrEnum):
    # FR-ACC-07, lowest to highest.
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"


class DepartmentKind(enum.StrEnum):
    NORMAL = "normal"
    ORG_WIDE = "org_wide"
    UNASSIGNED = "unassigned"


class DepartmentStatus(enum.StrEnum):
    PROVISIONING = "provisioning"
    ACTIVE = "active"
    ARCHIVED = "archived"


def org_wide_id(tenant_id: uuid.UUID) -> uuid.UUID:
    """FR-ACC-02: system departments have ids fixed per tenant."""
    return uuid.uuid5(tenant_id, DepartmentKind.ORG_WIDE.value)


def unassigned_id(tenant_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(tenant_id, DepartmentKind.UNASSIGNED.value)


class ScopeEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    department_id: uuid.UUID
    classifications: tuple[Classification, ...]


class Scope(BaseModel):
    """What one caller may search (FR-ACC-05). Built only by `AccessService` (`resolve_scope`
    for searches, `reach` for checks); the default is empty, so a search without a resolved
    scope finds nothing (NFR-ACC-02)."""

    model_config = ConfigDict(frozen=True)

    entries: tuple[ScopeEntry, ...] = ()
    # BR-ACC-04: a Super Admin asked for "all" or named departments; such a search is audited.
    cross_department: bool = False

    @property
    def department_ids(self) -> list[uuid.UUID]:
        return [e.department_id for e in self.entries]

    def allows(self, department_ids: list[uuid.UUID], classification: str) -> bool:
        """True when a document with these departments and classification is visible."""
        wanted = set(department_ids)
        return any(
            e.department_id in wanted and classification in e.classifications for e in self.entries
        )


# FR-ACC-05 / FR-ACC-12: a request names departments, "all" (Super Admin), or nothing.
RequestedDepartments = list[uuid.UUID] | Literal["all"] | None


class DepartmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class DepartmentRename(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class DepartmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    kind: DepartmentKind
    status: DepartmentStatus


class MembershipIn(BaseModel):
    user_id: uuid.UUID
    role: DepartmentRole


class MembershipOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    department_id: uuid.UUID
    role: DepartmentRole


class PurgeRequested(BaseModel):
    """FR-ACC-16: step one of a purge; send the token back to confirm."""

    confirm_token: str
    expires_in: int


class PurgeConfirm(BaseModel):
    confirm_token: str = Field(min_length=1, max_length=128)


class AccessRule(BaseModel):
    """One permission rule in CASL shape (FR-ACC-21)."""

    action: str
    subject: str
    conditions: dict[str, Any] | None = None


class MyDepartment(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    kind: DepartmentKind
    role: str


class MeOut(BaseModel):
    super_admin: bool
    departments: list[MyDepartment]
    rules: list[AccessRule]
