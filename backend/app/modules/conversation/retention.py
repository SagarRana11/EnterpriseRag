"""Conversation retention (spec 020, FR-OPS-01..04; MD-8). A conversation is deleted, with its
messages, once nobody has written in it for `CONVERSATION_RETENTION_DAYS`. Free of Arq."""

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.modules.conversation.repository import ConversationRepository

log = logging.getLogger(__name__)

BATCH = 200

# Deletes what other modules keep about the given messages (C-ARCH-1).
ForgetMessages = Callable[[list[uuid.UUID]], Awaitable[int]]


@dataclass(frozen=True)
class RetentionPlan:
    cutoff: datetime
    conversations: list[uuid.UUID] = field(default_factory=list)


async def plan_retention(repo: ConversationRepository, now: datetime, days: int) -> RetentionPlan:
    cutoff = now - timedelta(days=days)
    return RetentionPlan(cutoff, await repo.expired(cutoff, BATCH))


async def run_retention(
    repo: ConversationRepository, plan: RetentionPlan, forget: ForgetMessages
) -> int:
    """What refers to the messages goes first: if the worker stops in between, the next run
    still finds the conversations and finishes (L-0025). Only conversations that are still
    unused under their lock count, so one just used keeps its ratings too (BR-OPS-01)."""
    expired = await repo.lock_expired(plan.conversations, plan.cutoff)
    if not expired:
        return 0
    messages = await repo.message_ids(expired)
    related = await forget(messages)
    deleted = await repo.delete(expired)
    await repo.commit()
    log.info(
        "conversations_expired",
        extra={"conversations": deleted, "messages": len(messages), "related": related},
    )
    return deleted
