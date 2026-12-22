"""Online evaluation sweep (spec 017, FR-EVL-14, FR-EVL-15, MD-8). `plan_online_sample` reads
finished knowledge turns since the last mark and keeps a deterministic sample;
`run_online_sample` judges them. Runs only in the worker (NFR-EVL-01)."""

import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from app.modules.conversation.schemas import TurnReview
from app.modules.evaluation.judge import Judge
from app.modules.evaluation.models import OnlineScore
from app.modules.evaluation.repository import EvaluationRepository

log = logging.getLogger(__name__)

MARK = "online"
BATCH = 200  # turns read per sweep
KNOWLEDGE_INTENTS = frozenset({"knowledge", "follow_up"})
_MARKER = re.compile(r"\[(\d+)\]")


class TurnSource(Protocol):
    """`conversation.service.ConversationService` satisfies this."""

    async def review_turns(
        self,
        tenant_id: Any = None,
        message_ids: Any = None,
        since: datetime | None = None,
        limit: int = 500,
    ) -> list[TurnReview]: ...


def sampled(message_id: Any, rate: float) -> bool:
    """FR-EVL-14: deterministic by a hash of the message id, so reruns pick the same turns."""
    if rate <= 0:
        return False
    digest = hashlib.sha256(str(message_id).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64 < rate


def citation_validity(answer: str, citations: Sequence[dict[str, Any]]) -> float:
    """FR-EVL-14, D-0159: every `[n]` marker must resolve to a stored citation with text.
    Stored answers usually have markers stripped (D-0101); then the turn is valid when it has
    at least one citation with text."""
    usable = {int(c["n"]) for c in citations if c.get("n") is not None and c.get("text")}
    markers = {int(n) for n in _MARKER.findall(answer)}
    if markers:
        return round(len(markers & usable) / len(markers), 4)
    return 1.0 if usable else 0.0


@dataclass
class OnlinePlan:
    turns: list[TurnReview] = field(default_factory=list)
    read: int = 0
    mark: datetime | None = None


async def plan_online_sample(
    repo: EvaluationRepository, source: TurnSource, rate: float
) -> OnlinePlan:
    since = await repo.get_mark(MARK)
    turns = await source.review_turns(since=since, limit=BATCH)
    plan = OnlinePlan(read=len(turns), mark=turns[-1].created_at if turns else since)
    picks = [
        t
        for t in turns
        if t.intent in KNOWLEDGE_INTENTS and t.outcome is not None and sampled(t.message_id, rate)
    ]
    done = await repo.online_scored([t.message_id for t in picks])
    plan.turns = [t for t in picks if t.message_id not in done]
    return plan


async def run_online_sample(
    repo: EvaluationRepository, plan: OnlinePlan, judge: Judge, tracer: Any = None
) -> int:
    for turn in plan.turns:
        faith = await judge.faithfulness(turn.outcome, turn.answer, turn.citations)
        validity = citation_validity(turn.answer, turn.citations)
        await repo.add(
            OnlineScore(
                message_id=turn.message_id,
                tenant_id=turn.tenant_id,
                faithfulness=faith.value,
                citation_validity=validity,
                detail={"faithfulness": faith.model_dump(), "judge": judge.model},
            )
        )
        if tracer is not None and turn.trace_id:
            tracer(turn.trace_id, faith.value, validity)  # FR-EVL-15, never fails the sweep
    if plan.mark is not None:
        await repo.set_mark(MARK, plan.mark)
    await repo.commit()
    log.info("eval_online_sweep", extra={"read": plan.read, "scored": len(plan.turns)})
    return len(plan.turns)
