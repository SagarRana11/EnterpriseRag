"""Public service interface of the auth module."""

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import exists, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.modules.auth.models import RefreshToken, Role, Tenant, User
from app.modules.auth.repository import AuthRepository, SqlAuthRepository
from app.modules.auth.schemas import CurrentUser, TokenPair
from app.modules.auth.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)

__all__ = [
    "AuthError",
    "CurrentUser",
    "TenantMissingError",
    "TokenPair",
    "current_user",
    "get_current_user",
    "get_repo",
    "get_settings",
    "login",
    "logout",
    "refresh",
    "require_admin",
    "require_user",
    "seed_admin",
    "unauthorized",
]

logger = logging.getLogger(__name__)


# Serialises seeding across api replicas starting together.
_SEED_LOCK_KEY = 0x0A0D_5EED


class AuthError(Exception):
    """Credentials or token rejected. Callers answer with one generic 401."""


class TenantMissingError(RuntimeError):
    """DEFAULT_TENANT_ID names no tenant row (TD-0018)."""


async def seed_admin(engine: AsyncEngine, settings: Settings) -> bool:
    """Create the env Admin if none is active (FR-AUTH-02). Returns True if created."""
    if settings.admin_email is None or settings.admin_password is None:
        return False
    email = settings.admin_email.lower()
    tenant_id = settings.default_tenant_id
    try:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SEED_LOCK_KEY})
            if await session.get(Tenant, tenant_id) is None:
                raise TenantMissingError(f"default tenant {tenant_id} does not exist")
            # Any tenant: Phase 1 has one tenant (D-0032); revisit for multi-tenant.
            active_admin = exists().where(User.role == Role.ADMIN, User.is_active.is_(True))
            same_email = exists().where(
                User.tenant_id == tenant_id, func.lower(User.email) == email
            )
            if await session.scalar(select(active_admin | same_email)):
                return False
            session.add(
                User(
                    tenant_id=tenant_id,
                    email=email,
                    password_hash=hash_password(settings.admin_password.get_secret_value()),
                    role=Role.ADMIN,
                )
            )
    except IntegrityError:
        # Another api replica seeded the same email concurrently; its row wins.
        return False
    logger.info("seeded initial admin")
    return True


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _issue(
    repo: AuthRepository, settings: Settings, user: User, family_id: uuid.UUID, now: datetime
) -> TokenPair:
    refresh_token = new_refresh_token()
    await repo.add_refresh_token(
        RefreshToken(
            user_id=user.id,
            tenant_id=user.tenant_id,
            token_hash=hash_refresh_token(refresh_token),
            family_id=family_id,
            expires_at=now + timedelta(days=settings.refresh_token_days),
        )
    )
    await repo.commit()
    return TokenPair(
        access_token=create_access_token(user.id, user.tenant_id, user.role.value, settings, now),
        refresh_token=refresh_token,
        expires_in=settings.access_token_minutes * 60,
    )


async def login(
    repo: AuthRepository,
    settings: Settings,
    email: str,
    password: str,
    now: datetime | None = None,
) -> TokenPair:
    """FR-AUTH-03, with lockout (FR-AUTH-12). Phase 1 uses the default tenant (D-0032)."""
    now = now or _utcnow()
    user = await repo.user_by_email_for_update(settings.default_tenant_id, email.lower())
    # NFR-AUTH-04: always run one hash check, even for unknown or locked users.
    valid = verify_password(password, user.password_hash if user else None)
    if user is None:
        raise AuthError
    if user.locked_until is not None and user.locked_until > now:
        # Locked: same generic 401; failures here neither count nor extend the lock.
        raise AuthError
    if not valid:
        user.failed_logins += 1
        if user.failed_logins >= settings.auth_lockout_threshold:
            user.locked_until = now + timedelta(minutes=settings.auth_lockout_minutes)
            user.failed_logins = 0  # a fresh run of failures is needed after expiry
        await repo.commit()
        raise AuthError
    if not user.is_active:
        raise AuthError
    user.failed_logins = 0
    user.locked_until = None
    return await _issue(repo, settings, user, uuid.uuid4(), now)


async def refresh(
    repo: AuthRepository, settings: Settings, refresh_token: str, now: datetime | None = None
) -> TokenPair:
    """FR-AUTH-05: rotate; a revoked token presented again revokes all the user's tokens."""
    now = now or _utcnow()
    stored = await repo.refresh_token_for_update(hash_refresh_token(refresh_token))
    if stored is None:
        raise AuthError
    if stored.revoked_at is not None:
        await repo.revoke_user_tokens(stored.user_id, now)
        await repo.commit()
        raise AuthError
    user = await repo.user_by_id(stored.user_id)
    if stored.expires_at <= now or user is None or not user.is_active:  # BR-AUTH-05
        raise AuthError
    stored.revoked_at = now
    return await _issue(repo, settings, user, stored.family_id, now)


async def logout(
    repo: AuthRepository, user_id: uuid.UUID, refresh_token: str, now: datetime | None = None
) -> None:
    """FR-AUTH-06. Unknown, foreign or already revoked tokens are ignored."""
    stored = await repo.refresh_token_for_update(hash_refresh_token(refresh_token))
    if stored is not None and stored.user_id == user_id and stored.revoked_at is None:
        stored.revoked_at = now or _utcnow()
        await repo.commit()


async def current_user(
    repo: AuthRepository, settings: Settings, access_token: str, now: datetime | None = None
) -> CurrentUser:
    """Resolve an access JWT to its active user (FR-AUTH-11)."""
    try:
        claims = decode_access_token(access_token, settings, now or _utcnow())
        user_id = uuid.UUID(claims["sub"])
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise AuthError from exc
    user = await repo.user_by_id(user_id)
    # Tenant scoping will trust the claim, so it must match the user row (D-0032).
    if user is None or not user.is_active or claims["tenant_id"] != str(user.tenant_id):
        raise AuthError
    return CurrentUser(
        id=user.id,
        email=user.email,
        role=user.role.value,
        tenant_id=user.tenant_id,
        must_change_password=user.must_change_password,
    )


# FastAPI dependencies: the public way for routes in any module to require a user.

_bearer = HTTPBearer(auto_error=False)


def unauthorized() -> HTTPException:
    # Spec error handling: one generic 401, no hint which part failed.
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden() -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_repo(request: Request) -> AsyncIterator[AuthRepository]:
    # expire_on_commit=False: rows are read after commit; async sessions cannot lazy-load.
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlAuthRepository(session)


async def get_current_user(
    repo: Annotated[AuthRepository, Depends(get_repo)],
    settings: Annotated[Settings, Depends(get_settings)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    """Any valid user, including one who must change password (FR-AUTH-10 allow-list)."""
    if credentials is None:
        raise unauthorized()
    try:
        return await current_user(repo, settings, credentials.credentials)
    except AuthError as exc:
        raise unauthorized() from exc


async def require_user(
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> CurrentUser:
    """Default guard for protected routes (FR-AUTH-07, FR-AUTH-10)."""
    if user.must_change_password:
        raise _forbidden()
    return user


async def require_admin(user: Annotated[CurrentUser, Depends(require_user)]) -> CurrentUser:
    if user.role != Role.ADMIN.value:
        raise _forbidden()
    return user
