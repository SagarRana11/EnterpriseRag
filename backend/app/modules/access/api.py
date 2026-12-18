"""Access routes (spec 013). `require_user` is applied by main.py; each route's permission is
checked in `AccessService` (403 on `AccessDenied`). Tenant comes from the JWT only."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.modules.access.schemas import (
    DepartmentIn,
    DepartmentOut,
    DepartmentRename,
    MembershipIn,
    MembershipOut,
    MeOut,
    PurgeConfirm,
    PurgeRequested,
)
from app.modules.access.service import (
    AccessDenied,
    AccessService,
    ConflictError,
    NotFoundError,
    get_access,
)
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_user

router = APIRouter(tags=["access"])


Svc = Annotated[AccessService, Depends(get_access)]
User = Annotated[CurrentUser, Depends(require_user)]


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AccessDenied):
        return HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
    if isinstance(exc, NotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


_ERRORS = (AccessDenied, NotFoundError, ConflictError)


@router.get("/access/me")
async def me(svc: Svc, user: User) -> MeOut:
    """FR-ACC-21: the caller's departments, roles and CASL-shaped rules."""
    return await svc.me(user)


@router.get("/departments")
async def list_departments(svc: Svc, user: User) -> list[DepartmentOut]:
    return await svc.list_departments(user)


@router.post("/admin/departments", status_code=status.HTTP_201_CREATED)
async def create_department(body: DepartmentIn, svc: Svc, user: User) -> DepartmentOut:
    try:
        return await svc.create_department(user, body)
    except _ERRORS as exc:
        raise http_error(exc) from None


@router.patch("/admin/departments/{department_id}")
async def rename_department(
    department_id: uuid.UUID, body: DepartmentRename, svc: Svc, user: User
) -> DepartmentOut:
    try:
        return await svc.rename_department(user, department_id, body.name)
    except _ERRORS as exc:
        raise http_error(exc) from None


@router.post("/admin/departments/{department_id}/archive")
async def archive_department(department_id: uuid.UUID, svc: Svc, user: User) -> DepartmentOut:
    try:
        return await svc.archive_department(user, department_id)
    except _ERRORS as exc:
        raise http_error(exc) from None


@router.post("/admin/departments/{department_id}/purge")
async def request_purge(department_id: uuid.UUID, svc: Svc, user: User) -> PurgeRequested:
    try:
        return await svc.request_purge(user, department_id)
    except _ERRORS as exc:
        raise http_error(exc) from None


@router.post(
    "/admin/departments/{department_id}/purge/confirm", status_code=status.HTTP_204_NO_CONTENT
)
async def confirm_purge(department_id: uuid.UUID, body: PurgeConfirm, svc: Svc, user: User) -> None:
    try:
        await svc.confirm_purge(user, department_id, body.confirm_token)
    except _ERRORS as exc:
        raise http_error(exc) from None


@router.get("/departments/{department_id}/members")
async def list_members(department_id: uuid.UUID, svc: Svc, user: User) -> list[MembershipOut]:
    try:
        return await svc.list_members(user, department_id)
    except _ERRORS as exc:
        raise http_error(exc) from None


@router.put("/departments/{department_id}/members")
async def set_member(
    department_id: uuid.UUID, body: MembershipIn, svc: Svc, user: User
) -> MembershipOut:
    try:
        return await svc.set_member(user, department_id, body.user_id, body.role)
    except _ERRORS as exc:
        raise http_error(exc) from None


@router.delete(
    "/departments/{department_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_member(department_id: uuid.UUID, user_id: uuid.UUID, svc: Svc, user: User) -> None:
    try:
        await svc.remove_member(user, department_id, user_id)
    except _ERRORS as exc:
        raise http_error(exc) from None
