"""Arq side of the access module: the provisioning sweep (FR-ACC-10, spec 013 error handling).
A department whose collection could not be created stays `provisioning`; this retries it."""

import uuid
from typing import Any

from arq import cron
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.modules.access.service import AccessService, sql_repo_factory


class _Unused:
    """The worker purges nothing and writes no audit events."""

    async def purge_department(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        raise RuntimeError("the worker does not purge departments")

    async def record(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        kind: str,
        reason: str,
        refs: dict[str, Any],
        denied: bool = False,
    ) -> None:
        return None


def worker_access(ctx: dict[str, Any]) -> AccessService:
    """Permission checks for the worker; departments are managed in the API only."""
    unused = _Unused()
    return AccessService(
        repos=sql_repo_factory(async_sessionmaker(ctx["db_engine"], expire_on_commit=False)),
        provisioner=ctx["collection_provisioner"],
        purger=unused,
        audit=unused,
    )


async def provision_sweep(ctx: dict[str, Any]) -> int:
    settings: Settings = ctx["access_settings"]
    return await worker_access(ctx).provision_pending(settings.default_tenant_id)


def access_cron(settings: Settings) -> list[Any]:
    minutes = settings.index_sweep_minutes
    # Offset 3 from the ingestion and chunking crons; one run at a time.
    return [
        cron(provision_sweep, minute=set(range(3 % minutes, 60, minutes)), unique=True, timeout=120)
    ]
