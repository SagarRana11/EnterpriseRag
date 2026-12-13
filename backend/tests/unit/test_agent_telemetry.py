"""NFR-AGT-02: turn metrics by intent/outcome and first-token latency, bounded labels."""

import uuid

from app.core.metrics import REGISTRY
from app.modules.agent.schemas import TurnInput
from app.modules.agent.service import AgentService
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync

T = uuid.UUID("00000000-0000-0000-0000-000000000001")


def _v(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


@sync
async def test_nfr_agt_02_turn_metrics() -> None:
    before_turns = _v("agent_turns_total", intent="knowledge", outcome="answered")
    before_first = _v("agent_first_token_seconds_count", intent="knowledge")
    before_total = _v("agent_turn_duration_seconds_count", intent="knowledge")
    before_down = _v("agent_turns_total", intent="knowledge", outcome="retrieval_unavailable")
    llm = FakeLLM(
        json_replies=['{"intent":"knowledge"}'], replies=["A [1].\n<<OUTCOME: answered>>"]
    )
    svc = AgentService(llm, FakeSearch([make_hit("a")]))
    [e async for e in svc.run_turn(TurnInput(tenant_id=T, message="q", session_id="c1"))]
    assert _v("agent_turns_total", intent="knowledge", outcome="answered") == before_turns + 1
    assert _v("agent_first_token_seconds_count", intent="knowledge") == before_first + 1
    assert _v("agent_turn_duration_seconds_count", intent="knowledge") == before_total + 1

    down = AgentService(FakeLLM(json_replies=['{"intent":"knowledge"}']), FakeSearch(down=True))
    [e async for e in down.run_turn(TurnInput(tenant_id=T, message="q"))]
    assert (
        _v("agent_turns_total", intent="knowledge", outcome="retrieval_unavailable")
        == before_down + 1
    )
