"""Arq wrapper for conversation retention (MD-7). `forget_messages` is wired by worker.py."""

from datetime import UTC, datetime
from typing import Any

from arq import cron
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.conversation.repository import SqlConversationRepository
from app.modules.conversation.retention import BATCH, plan_retention, run_retention

RETENTION_TIMEOUT_S = 600


async def retention_job(ctx: dict[str, Any]) -> int:
    days = ctx["conversation_retention_days"]
    total = 0
    while True:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            repo = SqlConversationRepository(session)
            plan = await plan_retention(repo, datetime.now(UTC), days)
            deleted = await run_retention(repo, plan, ctx["forget_messages"])
        total += deleted
        # `deleted == 0`: every planned conversation was used again meanwhile.
        if len(plan.conversations) < BATCH or deleted == 0:
            return total


def conversation_cron(settings: Settings) -> list[Any]:
    if settings.conversation_retention_days == 0:
        return []
    # Hourly, not at one fixed hour: a laptop worker is often off at night. An empty run is one
    # query. Minute 7 keeps clear of the other sweeps.
    return [cron(retention_job, minute={7}, unique=True, timeout=RETENTION_TIMEOUT_S)]
