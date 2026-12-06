"""Public service interface of the auth module."""

import logging

from sqlalchemy import exists, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.modules.auth.models import Role, Tenant, User
from app.modules.auth.security import hash_password

logger = logging.getLogger(__name__)


# Serialises seeding across api replicas starting together.
_SEED_LOCK_KEY = 0x0A0D_5EED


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
