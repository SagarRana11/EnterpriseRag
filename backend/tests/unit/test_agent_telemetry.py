"""NFR-AGT-02, NFR-AGL-02: turn metrics by intent/outcome/level, first-token latency and the L2
retry-loop histogram, bounded labels (AC-AGL-06)."""

import json
import uuid

from app.core.metrics import REGISTRY
from app.modules.agent.schemas import L2Params, TurnInput
from app.modules.agent.service import AgentService
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync

T = uuid.UUID("00000000-0000-0000-0000-000000000001")
L2 = L2Params(enabled=True, max_subquestions=3, max_retries=1, expansions=2, hyde=False)


def _v(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


@sync
async def test_nfr_agt_02_turn_metrics() -> None:
    before_turns = _v("agent_turns_total", intent="knowledge", outcome="answered", level="l1")
    before_first = _v("agent_first_token_seconds_count", intent="knowledge", level="l1")
    before_total = _v("agent_turn_duration_seconds_count", intent="knowledge", level="l1")
    before_down = _v(
        "agent_turns_total", intent="knowledge", outcome="retrieval_unavailable", level="l1"
    )
    llm = FakeLLM(
        json_replies=['{"intent":"knowledge"}'], replies=["A [1].\n<<OUTCOME: answered>>"]
    )
    svc = AgentService(llm, FakeSearch([make_hit("a")]))
    [e async for e in svc.run_turn(TurnInput(tenant_id=T, message="q", session_id="c1"))]
    assert (
        _v("agent_turns_total", intent="knowledge", outcome="answered", level="l1")
        == before_turns + 1
    )
    assert _v("agent_first_token_seconds_count", intent="knowledge", level="l1") == before_first + 1
    assert (
        _v("agent_turn_duration_seconds_count", intent="knowledge", level="l1") == before_total + 1
    )

    down = AgentService(FakeLLM(json_replies=['{"intent":"knowledge"}']), FakeSearch(down=True))
    [e async for e in down.run_turn(TurnInput(tenant_id=T, message="q"))]
    assert (
        _v("agent_turns_total", intent="knowledge", outcome="retrieval_unavailable", level="l1")
        == before_down + 1
    )


@sync
async def test_ac_agl_06_l2_metrics_by_level_and_loop_histogram() -> None:
    labels = {"intent": "knowledge", "outcome": "partial", "level": "l2"}
    before_turns = _v("agent_turns_total", **labels)
    before_total = _v("agent_turn_duration_seconds_count", intent="knowledge", level="l2")
    before_loops = _v("agent_l2_retry_loops_count")
    before_one = _v("agent_l2_retry_loops_bucket", le="1.0")
    before_zero = _v("agent_l2_retry_loops_bucket", le="0.0")
    insufficient = json.dumps({"sufficient": False, "missing": ["part-time leave"]})
    exp = json.dumps({"queries": ["a", "b"]})
    llm = FakeLLM(
        json_replies=[
            json.dumps({"intent": "knowledge", "complex": True}),
            json.dumps({"subquestions": ["full-time leave", "part-time leave"]}),
            exp,
            exp,
            insufficient,
            exp,
            insufficient,
        ],
        replies=["Full-time get 24 days [1].\n<<OUTCOME: answered>>"],
    )
    hit = make_hit("Full-time staff get 24 days.")
    svc = AgentService(llm, FakeSearch(many=[[hit], [hit]]), l2=L2)
    [e async for e in svc.run_turn(TurnInput(tenant_id=T, message="compare"))]
    assert _v("agent_turns_total", **labels) == before_turns + 1
    assert (
        _v("agent_turn_duration_seconds_count", intent="knowledge", level="l2") == before_total + 1
    )
    assert _v("agent_l2_retry_loops_count") == before_loops + 1
    assert _v("agent_l2_retry_loops_bucket", le="1.0") == before_one + 1  # one retry loop
    assert _v("agent_l2_retry_loops_bucket", le="0.0") == before_zero


@sync
async def test_ac_agl_06_l1_turn_not_in_loop_histogram() -> None:
    before_loops = _v("agent_l2_retry_loops_count")
    llm = FakeLLM(
        json_replies=['{"intent":"knowledge"}'], replies=["A [1].\n<<OUTCOME: answered>>"]
    )
    svc = AgentService(llm, FakeSearch([make_hit("a")]))
    [e async for e in svc.run_turn(TurnInput(tenant_id=T, message="q"))]
    assert _v("agent_l2_retry_loops_count") == before_loops
