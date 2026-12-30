"""Public service interface of the auth module."""

import logging
import uuid
from collections.abc import AsyncIterator, Collection
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy import exists, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import security_logger
from app.modules.auth.models import RefreshToken, Role, Tenant, User
from app.modules.auth.ratelimit import Cooldown, RateLimited, RateLimiter
from app.modules.auth.repository import AuthRepository, DuplicateEmailError, SqlAuthRepository
from app.modules.auth.schemas import CurrentUser, TokenPair, UserOut, UserRef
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
    "ConflictError",
    "NotFoundError",
    "UserOut",
    "change_password",
    "create_user",
    "get_user",
    "list_users",
    "limit_user_lookup",
    "search_users",
    "AuthRepository",
    "RateLimiter",
    "UserRef",
    "reset_password",
    "update_user",
    "CurrentUser",
    "TenantMissingError",
    "TokenPair",
    "current_user",
    "get_current_user",
    "get_rate_limiter",
    "rate_limit_login",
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


class ConflictError(Exception):
    """Request conflicts with current state: duplicate email or BR-AUTH-03."""


class NotFoundError(Exception):
    """No such user in the caller's tenant."""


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


def _event(name: str, level: int = logging.INFO, **fields: object) -> None:
    """FR-AUTH-15 security event. Fields are ids and reasons only: never emails of failed
    attempts, passwords or tokens (NFR-AUTH-01, AC-AUTH-12)."""
    security_logger().log(level, name, extra={k: str(v) for k, v in fields.items()})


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
        _event("login_failed", logging.WARNING, reason="unknown_user")
        raise AuthError
    if user.locked_until is not None and user.locked_until > now:
        # Locked: same generic 401; failures here neither count nor extend the lock.
        _event("login_failed", logging.WARNING, reason="locked", user_id=user.id)
        raise AuthError
    if not valid:
        user.failed_logins += 1
        locked = user.failed_logins >= settings.auth_lockout_threshold
        if locked:
            user.locked_until = now + timedelta(minutes=settings.auth_lockout_minutes)
            user.failed_logins = 0  # a fresh run of failures is needed after expiry
        await repo.commit()
        _event("login_failed", logging.WARNING, reason="bad_password", user_id=user.id)
        if locked:
            _event("account_locked", logging.WARNING, user_id=user.id, until=user.locked_until)
        raise AuthError
    if not user.is_active:
        _event("login_failed", logging.WARNING, reason="inactive", user_id=user.id)
        raise AuthError
    user.failed_logins = 0
    user.locked_until = None
    pair = await _issue(repo, settings, user, uuid.uuid4(), now)
    _event("login_succeeded", user_id=user.id)
    return pair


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
        _event("refresh_token_reuse", logging.WARNING, user_id=stored.user_id)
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
    return _current(user)


def _current(user: User) -> CurrentUser:
    return CurrentUser(
        id=user.id,
        email=user.email,
        role=user.role.value,
        tenant_id=user.tenant_id,
        must_change_password=user.must_change_password,
    )


def _user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        role=user.role.value,
        tenant_id=user.tenant_id,
        is_active=user.is_active,
        must_change_password=user.must_change_password,
    )


async def create_user(
    repo: AuthRepository, admin: CurrentUser, email: str, password: str, role: Role | str
) -> UserOut:
    """FR-AUTH-08 / BR-AUTH-01: Admin creates a user with a temporary password."""
    user = User(
        tenant_id=admin.tenant_id,
        email=email.lower(),
        password_hash=hash_password(password),
        role=Role(role),
        is_active=True,
        must_change_password=True,
        failed_logins=0,
    )
    try:
        await repo.add_user(user)
    except DuplicateEmailError as exc:
        raise ConflictError("email already exists") from exc
    await repo.commit()
    _event("user_created", actor_id=admin.id, target_id=user.id, role=user.role.value)
    return _user_out(user)


async def list_users(repo: AuthRepository, admin: CurrentUser) -> list[UserOut]:
    return [_user_out(u) for u in await repo.list_users(admin.tenant_id)]


async def search_users(
    repo: AuthRepository, tenant_id: uuid.UUID, prefix: str, limit: int
) -> list[UserRef]:
    """FR-ULK-01/04: active users of the tenant whose email starts with `prefix`."""
    return [
        UserRef(id=u.id, email=u.email) for u in await repo.search_users(tenant_id, prefix, limit)
    ]


async def limit_user_lookup(limiter: RateLimiter, settings: Settings, user_id: uuid.UUID) -> None:
    """NFR-ULK-01: per-user limit on the membership lookup; fails open like login."""
    try:
        await limiter.hit("user_lookup", str(user_id), settings.user_lookup_rate_per_min)
    except RateLimited as exc:
        raise _too_many(exc, "user_lookup", str(user_id)) from exc


async def _tenant_user(
    repo: AuthRepository, admin: CurrentUser, user_id: uuid.UUID, *, lock: bool = True
) -> User:
    user = await (repo.user_by_id_for_update(user_id) if lock else repo.user_by_id(user_id))
    if user is None or user.tenant_id != admin.tenant_id:
        raise NotFoundError
    return user


async def get_user(repo: AuthRepository, admin: CurrentUser, user_id: uuid.UUID) -> UserOut:
    return _user_out(await _tenant_user(repo, admin, user_id, lock=False))


async def update_user(
    repo: AuthRepository,
    admin: CurrentUser,
    user_id: uuid.UUID,
    *,
    role: Role | str | None,
    is_active: bool | None,
    now: datetime | None = None,
) -> UserOut:
    """FR-AUTH-08: change role or enable/disable, guarding BR-AUTH-03."""
    new_role = Role(role) if role is not None else None
    admin_ids = await repo.active_admin_ids_for_update(admin.tenant_id)
    if admin.id not in admin_ids:
        # Caller was demoted or disabled after require_admin ran; the lock makes this final.
        _event("user_update_rejected", logging.WARNING, actor_id=admin.id, reason="stale_admin")
        raise ConflictError("caller is no longer an active admin")
    user = await _tenant_user(repo, admin, user_id)
    demoting = user.role == Role.ADMIN and new_role == Role.USER
    disabling = user.is_active and is_active is False
    if demoting or disabling:
        reason = None
        if user.id == admin.id:
            reason = "self"
        elif user.is_active and user.role == Role.ADMIN and admin_ids == [user.id]:
            reason = "last_admin"
        if reason is not None:
            _event(
                "user_update_rejected",
                logging.WARNING,
                actor_id=admin.id,
                target_id=user.id,
                reason=reason,
            )
            raise ConflictError(
                "admins cannot demote or disable themselves"
                if reason == "self"
                else "the last active admin cannot be demoted or disabled"
            )
    old_role = user.role
    enabling = not user.is_active and is_active is True
    if new_role is not None:
        user.role = new_role
    if is_active is not None:
        user.is_active = is_active
    if disabling:
        await repo.revoke_user_tokens(user.id, now or _utcnow())  # BR-AUTH-05
    await repo.commit()
    if new_role is not None and new_role != old_role:
        _event(
            "role_changed",
            actor_id=admin.id,
            target_id=user.id,
            old=old_role.value,
            new=new_role.value,
        )
    if disabling:
        _event("user_disabled", actor_id=admin.id, target_id=user.id)
    if enabling:
        _event("user_enabled", actor_id=admin.id, target_id=user.id)
    return _user_out(user)


async def reset_password(
    repo: AuthRepository,
    admin: CurrentUser,
    user_id: uuid.UUID,
    password: str,
    now: datetime | None = None,
) -> None:
    """FR-AUTH-08: temporary password, forced change, sessions revoked, lockout cleared."""
    user = await _tenant_user(repo, admin, user_id)
    user.password_hash = hash_password(password)
    user.must_change_password = True
    user.failed_logins = 0
    user.locked_until = None
    await repo.revoke_user_tokens(user.id, now or _utcnow())
    await repo.commit()
    _event("password_reset", actor_id=admin.id, target_id=user.id)


async def change_password(
    repo: AuthRepository,
    settings: Settings,
    caller: CurrentUser,
    current_password: str,
    new_password: str,
    now: datetime | None = None,
) -> TokenPair:
    """FR-AUTH-09. All refresh tokens are revoked and a fresh pair returned: the server
    cannot tell which refresh token the caller holds, so this keeps only the new session."""
    now = now or _utcnow()
    user = await repo.user_by_id_for_update(caller.id)
    if user is None or not user.is_active:
        raise AuthError
    if not verify_password(current_password, user.password_hash):
        _event("password_change_failed", logging.WARNING, user_id=user.id)
        raise AuthError
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    await repo.revoke_user_tokens(user.id, now)
    pair = await _issue(repo, settings, user, uuid.uuid4(), now)
    _event("password_changed", user_id=user.id)
    return pair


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


class UserDirectory:
    """Active accounts of a tenant, for modules that must know who else could act (BR-PII-04)."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def active_users(self, tenant_id: uuid.UUID) -> list[CurrentUser]:
        async with self._sessions() as session:
            users = await SqlAuthRepository(session).list_users(tenant_id)
        return [_current(u) for u in users if u.is_active]

    async def emails(
        self, tenant_id: uuid.UUID, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        """Also of closed accounts: a review names who worked on it."""
        async with self._sessions() as session:
            users = await SqlAuthRepository(session).list_users(tenant_id)
        return {u.id: u.email for u in users if u.id in user_ids}


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_repo(request: Request) -> AsyncIterator[AuthRepository]:
    # expire_on_commit=False: rows are read after commit; async sessions cannot lazy-load.
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlAuthRepository(session)


def get_rate_limiter(request: Request) -> RateLimiter:
    return RateLimiter(request.app.state.redis)


def _too_many(exc: RateLimited, scope: str, key: str) -> HTTPException:
    _event("rate_limit_exceeded", logging.WARNING, scope=scope, key=key)
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many requests",
        headers={"Retry-After": str(exc.retry_after)},
    )


async def rate_limit_login(
    request: Request,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """FR-AUTH-13: per-IP limit on /auth/login (direct peer address; see TD-0022)."""
    ip = request.client.host if request.client else "unknown"
    try:
        await limiter.hit("login", ip, settings.login_rate_limit_per_minute)
    except RateLimited as exc:
        raise _too_many(exc, "login", ip) from exc


async def get_current_user(
    repo: Annotated[AuthRepository, Depends(get_repo)],
    settings: Annotated[Settings, Depends(get_settings)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    """Any valid user, including one who must change password (FR-AUTH-10 allow-list).
    Every authenticated route passes here, so the per-user limit (FR-AUTH-13) lives here too."""
    if credentials is None:
        raise unauthorized()
    try:
        user = await current_user(repo, settings, credentials.credentials)
    except AuthError as exc:
        _event("authentication_failed", logging.WARNING, reason="invalid_token")
        raise unauthorized() from exc
    try:
        await limiter.hit("user", str(user.id), settings.rate_limit_per_minute)
    except RateLimited as exc:
        raise _too_many(exc, "user", str(user.id)) from exc
    return user


async def require_user(
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> CurrentUser:
    """Default guard for protected routes (FR-AUTH-07, FR-AUTH-10)."""
    if user.must_change_password:
        _event("authorisation_denied", logging.WARNING, user_id=user.id, reason="must_change")
        raise _forbidden()
    return user


async def require_admin(user: Annotated[CurrentUser, Depends(require_user)]) -> CurrentUser:
    if user.role != Role.ADMIN.value:
        _event("authorisation_denied", logging.WARNING, user_id=user.id, reason="not_admin")
        raise _forbidden()
    return user


# --- Chat cooldown (FR-GRD-13, D-0121) -----------------------------------------------------------
CHAT_COOLDOWN = "chat"


async def require_chat_allowed(
    request: Request, user: Annotated[CurrentUser, Depends(require_user)]
) -> CurrentUser:
    """Sending chat messages only: a user in cooldown gets 429 with Retry-After."""
    left = await Cooldown(request.app.state.redis).remaining(CHAT_COOLDOWN, str(user.id))
    if left:
        _event("chat_cooldown_rejected", logging.WARNING, user_id=user.id)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many blocked messages, retry later",
            headers={"Retry-After": str(left)},
        )
    return user


async def record_input_block(redis: Redis, settings: Settings, user_id: uuid.UUID | None) -> None:
    """One input-rail block by this user; enough of them start the chat cooldown."""
    if user_id is None:
        return
    started = await Cooldown(redis).strike(
        CHAT_COOLDOWN,
        str(user_id),
        settings.guardrail_cooldown_blocks,
        settings.guardrail_cooldown_window_s,
        settings.guardrail_cooldown_s,
    )
    if started:
        _event("chat_cooldown_started", logging.WARNING, user_id=user_id)
