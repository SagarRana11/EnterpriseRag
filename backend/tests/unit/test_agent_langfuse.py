"""Spec 010 Langfuse detail (FR-ATR-04/05): each graph node is a child span with input and its
decision; each LLM call is a generation with prompt, output, model and tokens. Content-gated
(FR-TRC-01). Recording fake Langfuse client (external port)."""

import json
import uuid
from collections.abc import Iterator

import httpx
import pytest
from pydantic import BaseModel

from app.core.ai.llm import ChatMessage, OllamaLLM
from app.core.tracing import shutdown_tracing
from app.modules.agent.schemas import L2Params, TurnInput
from app.modules.agent.service import AgentService
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.settings_fakes import make_settings
from tests.unit.test_content_tracing import RecordingClient, _enable

T = uuid.UUID("00000000-0000-0000-0000-000000000001")


def j(**kw: object) -> str:
    return json.dumps(kw)


@pytest.fixture
def client() -> Iterator[RecordingClient]:
    yield RecordingClient()
    shutdown_tracing()


async def _l2_turn() -> None:
    llm = FakeLLM(
        json_replies=[
            j(intent="knowledge", complex=True),
            j(subquestions=["full-time leave", "part-time leave"]),
            j(queries=["a"], passage="h1"),
            j(queries=["b"], passage="h2"),
            j(sufficient=True, missing=[]),
        ],
        replies=["Answer [1].\n<<OUTCOME: answered>>"],
    )
    l2 = L2Params(enabled=True, max_subquestions=3, max_retries=1, expansions=1, hyde=True)
    svc = AgentService(llm, FakeSearch([make_hit("Full-time staff get 24 days.")]), l2=l2)
    async for _ in svc.run_turn(TurnInput(tenant_id=T, message="Compare leave")):
        pass


@sync
async def test_fr_atr_04_node_spans_with_input_and_decision(client: RecordingClient) -> None:
    _enable(client, content=True)
    await _l2_turn()
    names = [s["name"] for s in client.spans]
    assert names[0] == "agent.turn"
    assert names[1:] == [
        "agent.classify",
        "agent.rewrite",
        "agent.plan",
        "agent.enhance",
        "agent.retrieve_many",
        "agent.evaluate",
        "agent.answer",
    ]
    plan = client.by_name("agent.plan")
    assert plan["input"] == {"question": "Compare leave"}
    assert plan["output"] == {"subquestions": ["full-time leave", "part-time leave"]}
    rm = client.by_name("agent.retrieve_many")
    assert rm["input"]["queries"] == ["full-time leave", "part-time leave", "a", "b"]
    assert rm["output"]["hits"][0]["text"] == "Full-time staff get 24 days."  # full text
    assert client.by_name("agent.turn")["metadata"]["level"] == "l2"


@sync
async def test_fr_trc_01_no_node_content_without_flag(client: RecordingClient) -> None:
    _enable(client, content=False)
    await _l2_turn()
    plan = client.by_name("agent.plan")
    assert set(plan) == {"name"}


class Plan(BaseModel):
    subquestions: list[str]


@sync
async def test_fr_atr_05_llm_generation_recorded(client: RecordingClient) -> None:
    _enable(client, content=True)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": '{"subquestions":["a"]}'},
                "done": True,
                "prompt_eval_count": 11,
                "eval_count": 4,
            },
        )

    llm = OllamaLLM(
        make_settings(), http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    out = await llm.complete_json([ChatMessage("user", "split it")], Plan, max_tokens=50)
    assert out.subquestions == ["a"]
    gen = client.by_name("llm.json.Plan")
    assert gen["as_type"] == "generation" and gen["model"] == llm.model
    assert gen["input"][-1] == {"role": "user", "content": "split it"}
    assert gen["output"] == '{"subquestions":["a"]}'
    assert gen["usage_details"] == {"input": 11, "output": 4}
    assert gen["model_parameters"]["max_tokens"] == 50
