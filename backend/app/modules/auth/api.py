"""HTTP routes for the auth module."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.auth import service
from app.modules.auth.repository import AuthRepository, SqlAuthRepository
from app.modules.auth.schemas import CurrentUser, LoginRequest, RefreshRequest, TokenPair

router = APIRouter(prefix="/auth", tags=["auth"])

_bearer = HTTPBearer(auto_error=False)


def _unauthorized() -> HTTPException:
    # Spec error handling: one generic 401, no hint which part failed.
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_repo(request: Request) -> AsyncIterator[AuthRepository]:
    # expire_on_commit=False: rows are read after commit; async sessions cannot lazy-load.
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlAuthRepository(session)


Repo = Annotated[AuthRepository, Depends(get_repo)]
Config = Annotated[Settings, Depends(get_settings)]


async def get_current_user(
    repo: Repo,
    settings: Config,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    if credentials is None:
        raise _unauthorized()
    try:
        return await service.current_user(repo, settings, credentials.credentials)
    except service.AuthError as exc:
        raise _unauthorized() from exc


User = Annotated[CurrentUser, Depends(get_current_user)]


@router.post("/login")
async def login(body: LoginRequest, repo: Repo, settings: Config) -> TokenPair:
    try:
        return await service.login(repo, settings, body.email, body.password)
    except service.AuthError as exc:
        raise _unauthorized() from exc


@router.post("/refresh")
async def refresh(body: RefreshRequest, repo: Repo, settings: Config) -> TokenPair:
    try:
        return await service.refresh(repo, settings, body.refresh_token)
    except service.AuthError as exc:
        raise _unauthorized() from exc


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshRequest, repo: Repo, user: User) -> Response:
    await service.logout(repo, user.id, body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me")
async def me(user: User) -> CurrentUser:
    return user
