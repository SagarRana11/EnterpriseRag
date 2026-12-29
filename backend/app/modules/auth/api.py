"""HTTP routes for the auth module."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status

from app.core.config import Settings
from app.modules.auth import service
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    CreateUserRequest,
    CurrentUser,
    LoginRequest,
    RefreshRequest,
    ResetPasswordRequest,
    TokenPair,
    UpdateUserRequest,
    UserOut,
)
from app.modules.auth.service import (
    get_current_user,
    get_repo,
    get_settings,
    rate_limit_login,
    require_admin,
)

router = APIRouter(prefix="/auth", tags=["auth"])
# FR-AUTH-08: every route here is Admin-only.
admin_router = APIRouter(
    prefix="/admin/users", tags=["admin"], dependencies=[Depends(require_admin)]
)

Repo = Annotated[AuthRepository, Depends(get_repo)]
Config = Annotated[Settings, Depends(get_settings)]
# FR-AUTH-10: /me and /logout stay reachable while a password change is pending.
AnyUser = Annotated[CurrentUser, Depends(get_current_user)]
Admin = Annotated[CurrentUser, Depends(require_admin)]


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _conflict(exc: service.ConflictError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.post("/login", dependencies=[Depends(rate_limit_login)])
async def login(body: LoginRequest, repo: Repo, settings: Config) -> TokenPair:
    try:
        return await service.login(repo, settings, body.email, body.password)
    except service.AuthError as exc:
        raise service.unauthorized() from exc


@router.post("/refresh")
async def refresh(body: RefreshRequest, repo: Repo, settings: Config) -> TokenPair:
    try:
        return await service.refresh(repo, settings, body.refresh_token)
    except service.AuthError as exc:
        raise service.unauthorized() from exc


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshRequest, repo: Repo, user: AnyUser) -> Response:
    await service.logout(repo, user.id, body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me")
async def me(user: AnyUser) -> CurrentUser:
    return user


@router.post("/password")
async def change_password(
    body: ChangePasswordRequest, repo: Repo, settings: Config, user: AnyUser
) -> TokenPair:
    try:
        return await service.change_password(
            repo, settings, user, body.current_password, body.new_password
        )
    except service.AuthError as exc:
        raise service.unauthorized() from exc


@admin_router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(body: CreateUserRequest, repo: Repo, admin: Admin) -> UserOut:
    try:
        return await service.create_user(repo, admin, body.email, body.password, body.role)
    except service.ConflictError as exc:
        raise _conflict(exc) from exc


@admin_router.get("")
async def list_users(repo: Repo, admin: Admin) -> list[UserOut]:
    return await service.list_users(repo, admin)


@admin_router.get("/{user_id}")
async def get_user(user_id: uuid.UUID, repo: Repo, admin: Admin) -> UserOut:
    try:
        return await service.get_user(repo, admin, user_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@admin_router.patch("/{user_id}")
async def update_user(
    user_id: uuid.UUID, body: UpdateUserRequest, repo: Repo, admin: Admin
) -> UserOut:
    try:
        return await service.update_user(
            repo, admin, user_id, role=body.role, is_active=body.is_active
        )
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise _conflict(exc) from exc


@admin_router.post("/{user_id}/reset-password", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(
    user_id: uuid.UUID, body: ResetPasswordRequest, repo: Repo, admin: Admin
) -> Response:
    try:
        await service.reset_password(repo, admin, user_id, body.password)
    except service.NotFoundError as exc:
        raise _not_found() from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
