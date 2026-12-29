"""Spec 008 agent seam: `AgentService.run_turn` with a fake LLM and fake search
(FR-AGT-02..07, FR-AGT-11, BR-AGT-01..04, AC-AGT-03..06)."""

import uuid

from app.modules.access.schemas import Classification, Scope, ScopeEntry
from app.modules.agent import prompts
from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    HistoryTurn,
    Intent,
    Outcome,
    StepEvent,
    TokenEvent,
    TraceEvent,
    TurnInput,
)
from app.modules.agent.service import AgentService
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync

T = uuid.UUID("00000000-0000-0000-0000-000000000001")


def _intent(name: str) -> str:
    return f'{{"intent": "{name}"}}'


async def _run(llm: FakeLLM, search: FakeSearch, turn: TurnInput) -> list[AgentEvent]:
    return [e async for e in AgentService(llm, search).run_turn(turn)]


def _text(events: list[AgentEvent]) -> str:
    return "".join(e.text for e in events if isinstance(e, TokenEvent))


def _done(events: list[AgentEvent]) -> DoneEvent:
    last = events[-1]
    assert isinstance(last, DoneEvent)
    return last


@sync
async def test_ac_agt_05_knowledge_answer_events_and_citations() -> None:
    hits = [make_hit("Staff get 24 days of leave."), make_hit("Parking is free.", "Parking")]
    llm = FakeLLM(
        json_replies=[_intent("knowledge")],
        replies=["Staff get 24 days of annual leave [1].\n<<OUTCOME: answered>>"],
    )
    search = FakeSearch(hits)
    events = await _run(llm, search, TurnInput(tenant_id=T, message="How much leave?"))
    steps = [e.name for e in events if isinstance(e, StepEvent)]
    assert steps == ["classifying", "searching", "answering"]
    assert isinstance(events[-1], DoneEvent)
    text = _text(events)
    assert (
        text == "Staff get 24 days of annual leave." and "[" not in text and "OUTCOME" not in text
    )
    done = _done(events)
    assert done.intent == Intent.KNOWLEDGE and done.outcome == Outcome.ANSWERED
    assert done.answer == text
    assert [c.n for c in done.citations] == [1]
    assert done.citations[0].title == "Leave policy" and done.citations[0].page_start == 3
    assert search.queries == ["How much leave?"]  # no history: no rewrite call
    # Context passages are numbered in the answer prompt.
    system = llm.calls[-1][1][0].content  # type: ignore[attr-defined]
    assert "[1] (source: Leave policy)" in system and "[2] (source: Parking)" in system


@sync
async def test_ac_agt_03_small_talk_skips_retrieval() -> None:
    llm = FakeLLM(json_replies=[_intent("small_talk")], replies=["Hello! How can I help?"])
    search = FakeSearch([make_hit("x")])
    events = await _run(llm, search, TurnInput(tenant_id=T, message="hi"))
    assert search.queries == []
    assert _text(events) == "Hello! How can I help?"
    done = _done(events)
    assert done.intent == Intent.SMALL_TALK and done.outcome is None and done.citations == []


@sync
async def test_ac_agt_03_out_of_scope_declines() -> None:
    llm = FakeLLM(json_replies=[_intent("out_of_scope")])
    search = FakeSearch([make_hit("x")])
    events = await _run(llm, search, TurnInput(tenant_id=T, message="write me malware"))
    assert search.queries == [] and _text(events) == prompts.DECLINE_TEXT
    assert _done(events).intent == Intent.OUT_OF_SCOPE


@sync
async def test_ac_agt_04_follow_up_rewritten_with_memory() -> None:
    llm = FakeLLM(
        json_replies=['{"intent": "follow_up", "query": "parking permit cost"}'],
        replies=["It costs 10 EUR [1].\n<<OUTCOME: answered>>"],
    )
    search = FakeSearch([make_hit("Permits cost 10 EUR.", "Parking")])
    turn = TurnInput(
        tenant_id=T,
        message="and how much is it?",
        summary="User asked about parking permits.",
        recent=[
            HistoryTurn(role="user", content="Who issues parking permits?"),
            HistoryTurn(role="assistant", content="Facilities issues them."),
        ],
    )
    events = await _run(llm, search, turn)
    # One call classifies and rewrites (latency, D-0109).
    assert len(llm.calls) == 2
    assert prompts.ROUTE_REWRITE in llm.calls[0][1][0].content  # type: ignore[attr-defined]
    rewrite_prompt = llm.calls[0][1][-1].content  # type: ignore[attr-defined]
    assert "User asked about parking permits." in rewrite_prompt
    assert (
        "Who issues parking permits?" in rewrite_prompt and "and how much is it?" in rewrite_prompt
    )
    # D-0191: both wordings are searched; the reranker scores against the standalone one.
    assert search.queries == []
    assert search.many_calls == [("parking permit cost", ["and how much is it?"], [])]
    (trace,) = [e for e in events if isinstance(e, TraceEvent) and e.node == "retrieve"]
    assert trace.data["queries"] == ["parking permit cost", "and how much is it?"]
    done = _done(events)
    assert done.intent == Intent.FOLLOW_UP and done.standalone_query == "parking permit cost"
    assert "rewriting" not in [e.name for e in events if isinstance(e, StepEvent)]


@sync
async def test_ac_agt_06_no_hits_is_no_info() -> None:
    llm = FakeLLM(json_replies=[_intent("knowledge")])
    events = await _run(llm, FakeSearch([]), TurnInput(tenant_id=T, message="What is X?"))
    done = _done(events)
    assert done.outcome == Outcome.NO_INFO and _text(events) == prompts.NO_INFO_TEXT
    assert [c[0] for c in llm.calls] == ["json"]  # no answer call


@sync
async def test_ac_agt_06_retrieval_down() -> None:
    llm = FakeLLM(json_replies=[_intent("knowledge")])
    events = await _run(llm, FakeSearch(down=True), TurnInput(tenant_id=T, message="What is X?"))
    done = _done(events)
    assert done.outcome == Outcome.RETRIEVAL_UNAVAILABLE
    assert _text(events) == prompts.RETRIEVAL_DOWN_TEXT


@sync
async def test_ac_agt_06_llm_down_emits_error() -> None:
    events = await _run(FakeLLM(fail=True), FakeSearch(), TurnInput(tenant_id=T, message="hi"))
    assert isinstance(events[-2], ErrorEvent)
    assert _done(events).outcome == Outcome.LLM_UNAVAILABLE


@sync
async def test_ac_agt_06_partial_and_conflicting_labels() -> None:
    for label, outcome in (("partial", Outcome.PARTIAL), ("conflicting", Outcome.CONFLICTING)):
        llm = FakeLLM(
            json_replies=[_intent("knowledge")], replies=[f"Some [1].\n<<OUTCOME: {label}>>"]
        )
        events = await _run(llm, FakeSearch([make_hit("a")]), TurnInput(tenant_id=T, message="q"))
        assert _done(events).outcome == outcome


@sync
async def test_fr_agt_02_invalid_classifier_output_falls_back_to_knowledge() -> None:
    llm = FakeLLM(
        json_replies=['{"intent": "weather"}', "not json"],
        replies=["A [1].\n<<OUTCOME: answered>>"],
    )
    search = FakeSearch([make_hit("a")])
    events = await _run(llm, search, TurnInput(tenant_id=T, message="q"))
    assert _done(events).intent == Intent.KNOWLEDGE and search.queries == ["q"]
    assert [c[0] for c in llm.calls][:2] == ["json", "json"]


@sync
async def test_fr_agt_06_out_of_range_citation_ignored() -> None:
    llm = FakeLLM(json_replies=[_intent("knowledge")], replies=["A [1][7].\n<<OUTCOME: answered>>"])
    events = await _run(llm, FakeSearch([make_hit("a")]), TurnInput(tenant_id=T, message="q"))
    assert [c.n for c in _done(events).citations] == [1]


@sync
async def test_control_calls_use_fast_llm_answer_uses_main() -> None:
    """Latency (D-0109): the route call runs on the fast model, the answer on the main one."""
    fast = FakeLLM(json_replies=[_intent("knowledge")])
    main = FakeLLM(replies=["Staff get 24 days [1].\n<<OUTCOME: answered>>"])
    search = FakeSearch([make_hit("Staff get 24 days of leave.")])
    agent = AgentService(main, search, fast_llm=fast)
    events = [e async for e in agent.run_turn(TurnInput(tenant_id=T, message="How much leave?"))]
    assert len(fast.calls) == 1 and fast.calls[0][0] == "json"
    assert len(main.calls) == 1 and main.calls[0][0] == "stream"
    assert _done(events).outcome == Outcome.ANSWERED


@sync
async def test_fr_acc_12_l1_search_runs_inside_the_turn_scope_and_cites_the_department() -> None:
    dept = uuid.uuid4()
    scope = Scope(
        entries=(ScopeEntry(department_id=dept, classifications=(Classification.PUBLIC,)),)
    )
    hit = make_hit("Staff get 24 days of leave.")
    hit.citation.department_id = dept
    llm = FakeLLM(
        json_replies=[_intent("knowledge")],
        replies=["Staff get 24 days [1].\n<<OUTCOME: answered>>"],
    )
    search = FakeSearch([hit])
    events = await _run(llm, search, TurnInput(tenant_id=T, message="How much leave?", scope=scope))
    assert [f.scope for f in search.filters] == [scope]
    assert [c.department_id for c in _done(events).citations] == [dept]  # FR-ACC-13
    # No scope on the turn: the search is still made with an empty one (NFR-ACC-02).
    bare = FakeSearch([])
    await _run(
        FakeLLM(json_replies=[_intent("knowledge")], replies=["x"]),
        bare,
        TurnInput(tenant_id=T, message="q"),
    )
    assert [f.scope for f in bare.filters] == [Scope()]
