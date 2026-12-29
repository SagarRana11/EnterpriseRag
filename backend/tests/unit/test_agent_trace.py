"""Spec 010 seams: agent trace events per node (FR-ATR-01/02, AC-ATR-01/03) and the Admin-only
SSE relay in conversation (FR-ATR-03, AC-ATR-02)."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    Intent,
    L2Params,
    Outcome,
    StepEvent,
    TokenEvent,
    TraceEvent,
    TurnInput,
)
from app.modules.agent.service import AgentService
from app.modules.auth.schemas import CurrentUser
from app.modules.conversation.service import ConversationService
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.settings_fakes import make_settings

T = uuid.UUID("00000000-0000-0000-0000-000000000001")
L2 = L2Params(enabled=True, max_subquestions=3, max_retries=1, expansions=2, hyde=True)
ANSWER = "A [1] B [2] C [3].\n<<OUTCOME: answered>>"
HITS = [make_hit("x" * 500), make_hit("Part-time pro rata."), make_hit("Contractors none.")]


def j(**kw: object) -> str:
    return json.dumps(kw)


async def _run(llm: FakeLLM, search: FakeSearch) -> list[AgentEvent]:
    svc = AgentService(llm, search, l2=L2)
    return [e async for e in svc.run_turn(TurnInput(tenant_id=T, message="Compare leave"))]


def _traces(events: list[AgentEvent]) -> list[TraceEvent]:
    return [e for e in events if isinstance(e, TraceEvent)]


@sync
async def test_ac_atr_01_l2_trace_order_and_payloads() -> None:
    subs = ["full-time leave", "part-time leave", "contractor leave"]
    llm = FakeLLM(
        json_replies=[
            j(intent="knowledge", complex=True),
            j(subquestions=subs),
            j(queries=["a1", "a2"], passage="h1"),
            j(queries=["b1", "b2"], passage="h2"),
            j(queries=["c1", "c2"], passage="h3"),
            j(sufficient=True, missing=[]),
        ],
        replies=[ANSWER],
    )
    events = await _run(llm, FakeSearch(HITS))
    traces = _traces(events)
    assert [t.node for t in traces] == [
        "classify",
        "rewrite",
        "plan",
        "enhance",
        "retrieve_many",
        "evaluate",
        "answer",
    ]
    by = {t.node: t.data for t in traces}
    assert by["classify"] == {"intent": "knowledge", "complex": True, "route": "l2"}
    assert by["plan"] == {"subquestions": subs}
    lanes = by["enhance"]["lanes"]
    assert [ln["subquestion"] for ln in lanes] == subs
    assert lanes[1] == {"subquestion": subs[1], "expansions": ["b1", "b2"], "hyde": "h2"}
    rm = by["retrieve_many"]
    assert rm["loop"] == 0 and rm["hyde_count"] == 3 and len(rm["hits"]) == 3
    assert len(rm["hits"][0]["snippet"]) == 300  # FR-ATR-02
    assert {"n", "document_id", "title", "score", "section"} <= rm["hits"][0].keys()
    assert by["evaluate"] == {"loop": 0, "judge": "llm", "sufficient": True, "missing": []}
    assert by["answer"] == {"outcome": "answered", "cited": [1, 2, 3]}
    # BR-ATR-02 / NFR-ATR-01: each trace fits one SSE line
    assert all(len(json.dumps(t.data)) <= 16_000 for t in traces)
    # trace follows its step: plan trace comes after the planning step
    order = [(type(e).__name__, getattr(e, "name", getattr(e, "node", ""))) for e in events]
    assert order.index(("StepEvent", "planning")) < order.index(("TraceEvent", "plan"))


@sync
async def test_retry_loop_traced() -> None:
    llm = FakeLLM(
        json_replies=[
            j(intent="knowledge", complex=True),
            j(subquestions=["p"]),
            j(queries=["e1"], passage="h"),
            j(sufficient=False, missing=["part-time"]),
            j(queries=["part-time leave"]),
            j(sufficient=True, missing=[]),
        ],
        replies=[ANSWER],
    )
    traces = _traces(await _run(llm, FakeSearch(HITS)))
    nodes = [t.node for t in traces]
    assert nodes.count("retrieve_many") == 2 and nodes.count("evaluate") == 2
    re = next(t for t in traces if t.node == "reformulate")
    assert re.data == {"loop": 1, "queries": ["part-time leave"]}
    assert [t.data["loop"] for t in traces if t.node == "evaluate"] == [0, 1]


@sync
async def test_ac_atr_03_plan_fallback_traced() -> None:
    llm = FakeLLM(
        json_replies=[j(intent="knowledge", complex=True), "not json", "not json"],
        replies=[ANSWER],
    )
    traces = _traces(await _run(llm, FakeSearch(HITS)))
    nodes = [t.node for t in traces]
    plan = next(t for t in traces if t.node == "plan")
    assert plan.data == {"fallback": "l1"}
    assert nodes.index("plan") < nodes.index("retrieve")


@sync
async def test_small_talk_traced() -> None:
    llm = FakeLLM(json_replies=[j(intent="small_talk", complex=False)], replies=["Hi!"])
    traces = _traces(await _run(llm, FakeSearch(HITS)))
    assert [t.node for t in traces] == ["classify", "small_talk"]
    assert traces[0].data["route"] == "small_talk"


class TraceAgent:
    async def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]:
        yield StepEvent(name="classifying")
        yield TraceEvent(node="classify", data={"intent": "knowledge"})
        yield TokenEvent(text="Hi")
        yield DoneEvent(intent=Intent.KNOWLEDGE, outcome=Outcome.ANSWERED, answer="Hi")


class NoDbService(ConversationService):
    def __init__(self) -> None:
        super().__init__(sessions=None, agent=TraceAgent(), llm=FakeLLM(), settings=make_settings())  # type: ignore[arg-type]

    async def _save(self, *a: Any, **kw: Any) -> uuid.UUID:
        return uuid.uuid4()

    async def _refresh_summary(self, *a: Any) -> None:
        return None


def _user(role: str) -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(), email="a@x.io", role=role, tenant_id=T, must_change_password=False
    )


async def _sse(role: str) -> str:
    svc = NoDbService()
    turn = TurnInput(tenant_id=T, message="q")
    return "".join([c async for c in svc.stream_turn(_user(role), uuid.uuid4(), turn)])


@sync
async def test_ac_atr_02_trace_only_for_admin() -> None:
    admin = await _sse("admin")
    assert 'event: trace\ndata: {"node":"classify","data":{"intent":"knowledge"}}\n\n' in admin
    user = await _sse("user")
    assert "event: trace" not in user
    assert "event: token" in user and "event: done" in user
