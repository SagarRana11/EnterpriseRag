"""Specs 018, 019: evidence sources beside passage search."""

import json
import uuid
from typing import Any

import pytest

from app.modules.access.schemas import Scope
from app.modules.agent.prompts import CLASSIFY_SYSTEM, NO_INFO_TEXT, RETRIEVAL_DOWN_TEXT
from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    L2Params,
    Outcome,
    SourceKind,
    StepEvent,
    TraceEvent,
    TurnInput,
)
from app.modules.agent.service import AgentService
from app.modules.retrieval.schemas import Hit
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.retrieval_fakes import SCOPE

T = uuid.uuid4()
ANSWER = "West holds 860.2 crore [1].\n<<OUTCOME: answered>>"


class FakeSource:
    def __init__(self, hits: list[Hit] | None = None, error: Exception | None = None) -> None:
        self.hits, self.error = hits or [], error
        self.calls: list[tuple[uuid.UUID, str, Scope]] = []
        self.offered: bool | Exception = True

    async def available(self, tenant_id: uuid.UUID, scope: Scope) -> bool:
        if isinstance(self.offered, Exception):
            raise self.offered
        return self.offered

    async def answer(self, tenant_id: uuid.UUID, question: str, scope: Scope) -> list[Hit]:
        self.calls.append((tenant_id, question, scope))
        if self.error:
            raise self.error
        return self.hits


def route(**flags: Any) -> str:
    return json.dumps({"intent": "knowledge", **flags})


async def run(svc: AgentService, message: str = "Total for West?") -> list[AgentEvent]:
    return [e async for e in svc.run_turn(TurnInput(tenant_id=T, message=message, scope=SCOPE))]


def done(events: list[AgentEvent]) -> DoneEvent:
    (out,) = [e for e in events if isinstance(e, DoneEvent)]
    return out


def steps(events: list[AgentEvent]) -> list[str]:
    return [e.name for e in events if isinstance(e, StepEvent)]


@sync
async def test_ac_tsq_06_table_evidence_comes_first_and_is_cited() -> None:
    table = FakeSource([make_hit("Result of a database query: 860.2", title="Register")])
    graph = FakeSource([make_hit("Connections found")])
    llm = FakeLLM(json_replies=[route(needs_table=True)], replies=[ANSWER])
    search = FakeSearch([make_hit("a chunk")])
    sources = {SourceKind.TABLE: table, SourceKind.GRAPH: graph}
    events = await run(AgentService(llm, search, sources=sources))
    assert steps(events) == ["classifying", "querying_tables", "searching", "answering"]
    assert table.calls == [(T, "Total for West?", SCOPE)] and graph.calls == []
    out = done(events)
    assert (out.outcome, out.citations[0].title) == (Outcome.ANSWERED, "Register")
    prompt = str(llm.calls[-1])
    assert prompt.index("database query: 860.2") < prompt.index("a chunk")
    assert "calculated over every row" in prompt and "lists links" not in prompt
    (trace,) = [e for e in events if isinstance(e, TraceEvent) and e.node == "lookup"]
    assert trace.data["used"] == ["table"]


@sync
async def test_fr_grf_09_both_sources_can_serve_one_question() -> None:
    sources = {
        SourceKind.TABLE: FakeSource([make_hit("T-evidence")]),
        SourceKind.GRAPH: FakeSource([make_hit("G-evidence")]),
    }
    llm = FakeLLM(json_replies=[route(needs_table=True, needs_graph=True)], replies=[ANSWER])
    events = await run(AgentService(llm, FakeSearch([make_hit("c")]), sources=sources))
    assert steps(events)[1:3] == ["querying_tables", "exploring_graph"]
    assert "T-evidence" in str(llm.calls[-1]) and "G-evidence" in str(llm.calls[-1])


@pytest.mark.parametrize("kind", list(SourceKind))
def test_ac_tsq_06_ac_grf_08_a_failing_source_leaves_the_passage_answer(kind: SourceKind) -> None:
    @sync
    async def go() -> None:
        sources = {kind: FakeSource(error=TimeoutError("down"))}
        llm = FakeLLM(json_replies=[route(**{f"needs_{kind.value}": True})], replies=[ANSWER])
        out = done(await run(AgentService(llm, FakeSearch([make_hit("a")]), sources=sources)))
        assert (out.outcome, out.degraded) == (Outcome.ANSWERED, [kind.value])

    go()


@pytest.mark.parametrize("offered", [False, RuntimeError("db down")])
def test_a_source_that_is_not_offered_changes_nothing(offered: bool | Exception) -> None:
    @sync
    async def go() -> None:
        graph = FakeSource([make_hit("G")])
        graph.offered = offered
        llm = FakeLLM(json_replies=[route(needs_graph=True)], replies=[ANSWER])
        svc = AgentService(llm, FakeSearch([make_hit("a")]), sources={SourceKind.GRAPH: graph})
        events = await run(svc)
        assert steps(events) == ["classifying", "searching", "answering"]
        assert llm.calls[0][1][0].content == CLASSIFY_SYSTEM  # type: ignore[attr-defined]

    go()


@pytest.mark.parametrize("complex_", [False, True])
@pytest.mark.parametrize("down", [False, True])
def test_fr_tsq_12_evidence_alone_is_enough(complex_: bool, down: bool) -> None:
    @sync
    async def go() -> None:
        sources = {SourceKind.TABLE: FakeSource([make_hit("Result")])}
        replies = [
            route(needs_table=True, complex=complex_),
            '{"subquestions": ["Total for West?"]}',
            '{"queries": ["q"], "passage": "p"}',
        ]
        llm = FakeLLM(json_replies=replies, replies=[ANSWER])
        search = FakeSearch([], down=down, coverage=[[0.9]])
        svc = AgentService(llm, search, l2=L2Params(enabled=True), sources=sources)
        out = done(await run(svc))
        assert (out.outcome, len(out.citations)) == (Outcome.ANSWERED, 1)
        assert ("retrieval" in out.degraded) == down

    go()


@pytest.mark.parametrize(("down", "text"), [(False, NO_INFO_TEXT), (True, RETRIEVAL_DOWN_TEXT)])
def test_no_evidence_and_no_passages_ends_as_before(down: bool, text: str) -> None:
    @sync
    async def go() -> None:
        llm = FakeLLM(json_replies=[route(needs_table=True)])
        svc = AgentService(llm, FakeSearch(down=down), sources={SourceKind.TABLE: FakeSource()})
        assert done(await run(svc)).answer == text

    go()


@sync
async def test_without_sources_the_route_prompt_and_path_do_not_change() -> None:
    llm = FakeLLM(json_replies=[route(needs_table=True, needs_graph=True)], replies=[ANSWER])
    events = await run(AgentService(llm, FakeSearch([make_hit("a")])))
    assert steps(events) == ["classifying", "searching", "answering"]
    assert llm.calls[0][1][0].content == CLASSIFY_SYSTEM  # type: ignore[attr-defined]
