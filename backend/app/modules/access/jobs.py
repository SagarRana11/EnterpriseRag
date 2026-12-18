"""Arq side of the access module: the provisioning sweep (FR-ACC-10, spec 013 error handling).
A department whose collection could not be created stays `provisioning`; this retries it."""

import uuid
from typing import Any

from arq import cron
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.modules.access.service import AccessService, sql_repo_factory


class _Unused:
    """The sweep only provisions: it purges nothing and writes no audit events."""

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


async def provision_sweep(ctx: dict[str, Any]) -> int:
    settings: Settings = ctx["access_settings"]
    unused = _Unused()
    service = AccessService(
        repos=sql_repo_factory(async_sessionmaker(ctx["db_engine"], expire_on_commit=False)),
        provisioner=ctx["collection_provisioner"],
        purger=unused,
        audit=unused,
    )
    return await service.provision_pending(settings.default_tenant_id)


def access_cron(settings: Settings) -> list[Any]:
    minutes = settings.index_sweep_minutes
    # Offset 3 from the ingestion and chunking crons; one run at a time.
    return [
        cron(provision_sweep, minute=set(range(3 % minutes, 60, minutes)), unique=True, timeout=120)
    ]
