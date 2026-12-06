"""HTTP routes for the auth module."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.core.config import Settings
from app.modules.auth import service
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import CurrentUser, LoginRequest, RefreshRequest, TokenPair
from app.modules.auth.service import get_current_user, get_repo, get_settings

router = APIRouter(prefix="/auth", tags=["auth"])

Repo = Annotated[AuthRepository, Depends(get_repo)]
Config = Annotated[Settings, Depends(get_settings)]
# FR-AUTH-10: /me and /logout stay reachable while a password change is pending.
AnyUser = Annotated[CurrentUser, Depends(get_current_user)]


@router.post("/login")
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
