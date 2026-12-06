"""Public service interface of the auth module."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from sqlalchemy import exists, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.modules.auth.models import RefreshToken, Role, Tenant, User
from app.modules.auth.repository import AuthRepository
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
    "login",
    "logout",
    "refresh",
    "seed_admin",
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
    """FR-AUTH-03. Phase 1 logs in against the default tenant (D-0032)."""
    now = now or _utcnow()
    user = await repo.user_by_email(settings.default_tenant_id, email.lower())
    # NFR-AUTH-04: always run one hash check, even for unknown emails.
    valid = verify_password(password, user.password_hash if user else None)
    if user is None or not valid or not user.is_active:
        raise AuthError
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
