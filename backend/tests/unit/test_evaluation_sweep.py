"""FR-EVL-14, FR-EVL-15, NFR-EVL-01, AC-EVL-07: online sample plan, judging, gauges."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.metrics import REGISTRY
from app.modules.conversation.schemas import TurnReview
from app.modules.evaluation import sweep, telemetry
from app.modules.evaluation.judge import Judge
from tests.unit.auth_fakes import sync
from tests.unit.evaluation_fakes import FakeEvalRepo
from tests.unit.test_evaluation_runner import ConstJudge

T0 = datetime(2026, 12, 1, tzinfo=UTC)
TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
IDS = [uuid.UUID(int=i) for i in range(1, 201)]


def _turn(i: int, intent: str = "knowledge", answer: str = "a", **kw: Any) -> TurnReview:
    cits = kw.pop("citations", [{"n": 1, "title": "T", "text": "t"}])
    return TurnReview(
        message_id=IDS[i],
        tenant_id=TENANT,
        conversation_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        question="q",
        answer=answer,
        intent=intent,
        outcome=kw.pop("outcome", "answered"),
        citations=cits,
        trace_id=kw.pop("trace_id", None),
        created_at=T0 + timedelta(minutes=i),
    )


class Turns:
    def __init__(self, turns: list[TurnReview]) -> None:
        self.turns, self.since_seen = turns, []  # type: list[TurnReview], list[datetime | None]

    async def review_turns(
        self,
        tenant_id: Any = None,
        message_ids: Any = None,
        since: datetime | None = None,
        limit: int = 500,
    ) -> list[TurnReview]:
        self.since_seen.append(since)
        return [t for t in self.turns if since is None or t.created_at > since][:limit]


def test_ac_evl_07_sample_is_deterministic_and_near_rate() -> None:
    picks = [i for i in IDS if sweep.sampled(i, 0.1)]
    assert picks == [i for i in IDS if sweep.sampled(i, 0.1)]
    assert 8 <= len(picks) <= 35
    assert not any(sweep.sampled(i, 0.0) for i in IDS)
    assert all(sweep.sampled(i, 1.0) for i in IDS)


@sync
async def test_ac_evl_07_plan_skips_non_knowledge_and_advances_mark() -> None:
    repo = FakeEvalRepo()
    turns = [
        _turn(0, "small_talk", outcome=None),
        _turn(1, "knowledge"),
        _turn(2, "follow_up"),
        _turn(3, "out_of_scope", outcome=None),
    ]
    src = Turns(turns)
    plan = await sweep.plan_online_sample(repo, src, rate=1.0)
    assert [t.message_id for t in plan.turns] == [IDS[1], IDS[2]] and plan.read == 4
    scored = await sweep.run_online_sample(repo, plan, Judge(ConstJudge(), 5))
    assert scored == 2 and repo.marks["online"] == turns[-1].created_at
    assert repo.online[IDS[1]].faithfulness == 0.5
    # The next sweep reads from the mark and re-scores nothing.
    again = await sweep.plan_online_sample(repo, src, rate=1.0)
    assert again.turns == [] and src.since_seen[-1] == turns[-1].created_at


@sync
async def test_fr_evl_14_rescans_never_duplicate_scores() -> None:
    repo = FakeEvalRepo()
    src = Turns([_turn(1)])
    plan = await sweep.plan_online_sample(repo, src, rate=1.0)
    await sweep.run_online_sample(repo, plan, Judge(ConstJudge(), 5))
    repo.marks.clear()  # a lost mark re-reads the same turns
    assert (await sweep.plan_online_sample(repo, src, rate=1.0)).turns == []


def test_fr_evl_14_citation_validity() -> None:
    cits = [{"n": 1, "text": "x"}, {"n": 2, "text": ""}]
    assert sweep.citation_validity("A [1] and B [2] and C [3]", cits) == round(1 / 3, 4)
    assert sweep.citation_validity("A [1]", cits) == 1.0
    assert sweep.citation_validity("markers stripped", cits) == 1.0  # D-0159
    assert sweep.citation_validity("no sources", []) == 0.0


@sync
async def test_fr_evl_15_scores_attached_to_trace_and_judge_error_kept() -> None:
    repo = FakeEvalRepo()
    seen: list[tuple[str, float | None, float]] = []
    plan = await sweep.plan_online_sample(
        repo, Turns([_turn(1, trace_id="tr-1", answer="fail-me")]), rate=1.0
    )
    await sweep.run_online_sample(
        repo, plan, Judge(ConstJudge("fail-me"), 5), lambda *a: seen.append(a)
    )
    row = repo.online[IDS[1]]
    assert row.faithfulness is None and row.detail["faithfulness"]["error"] == "LLMUnavailable"
    assert seen == [("tr-1", None, 1.0)]


@sync
async def test_fr_evl_15_gauges_refresh_from_rolling_means() -> None:
    async def means(since: datetime) -> dict[str, float | None]:
        assert since == T0 - telemetry.WINDOW
        return {"faithfulness": 0.82, "citation_validity": None}

    await telemetry.refresh_once(means, now=T0)
    got = REGISTRY.get_sample_value("eval_online_score", {"metric": "faithfulness"})
    assert got == 0.82


def test_ac_evl_07_nfr_evl_01_chat_path_has_no_evaluation_call() -> None:
    """The chat request path (conversation and agent modules) never imports evaluation."""
    root = Path(__file__).resolve().parents[2] / "app" / "modules"
    for module in ("conversation", "agent", "retrieval"):
        for f in (root / module).rglob("*.py"):
            assert "app.modules.evaluation" not in f.read_text(), f
