"""Spec 009 agent seam: L2 paths of `AgentService.run_turn` with a fake LLM and fake search
(FR-AGL-01..08, BR-AGL-01..04, AC-AGL-01..04)."""

import json
import uuid

from app.modules.access.schemas import Classification, Scope, ScopeEntry
from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    HistoryTurn,
    L2Params,
    Outcome,
    StepEvent,
    TokenEvent,
    TurnInput,
)
from app.modules.agent.service import AgentService
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync

T = uuid.UUID("00000000-0000-0000-0000-000000000001")
Q = "Compare leave for full-time and part-time staff"
L2 = L2Params(enabled=True, max_subquestions=3, max_retries=1, expansions=2, hyde=True)
FULL, PART = make_hit("Full-time staff get 24 days."), make_hit("Part-time staff get pro rata.")
ANSWER = "Full-time get 24 days [1]; part-time pro rata [2].\n<<OUTCOME: answered>>"


def j(**kw: object) -> str:
    return json.dumps(kw)


CLASSIFY = j(intent="knowledge", complex=True)
PLAN = j(subquestions=["full-time leave", "part-time leave"])
EXP = j(queries=["a", "b"])  # no passage: HyDE dropped
# One call per sub-question returns expansions and the HyDE passage (D-0110).
EXP1 = j(queries=["a", "b"], passage="Full-time hyde.")
EXP2 = j(queries=["a", "b"], passage="Part-time hyde.")


SCOPE = Scope(
    entries=(ScopeEntry(department_id=uuid.uuid4(), classifications=(Classification.INTERNAL,)),)
)


async def _run(llm: FakeLLM, search: FakeSearch, l2: L2Params = L2) -> list[AgentEvent]:
    svc = AgentService(llm, search, l2=l2)
    return [e async for e in svc.run_turn(TurnInput(tenant_id=T, message=Q, scope=SCOPE))]


def _steps(events: list[AgentEvent]) -> list[str]:
    return [e.name for e in events if isinstance(e, StepEvent)]


def _done(events: list[AgentEvent]) -> DoneEvent:
    assert isinstance(events[-1], DoneEvent)
    return events[-1]


@sync
async def test_ac_agl_01_complex_turn_full_l2_path() -> None:
    llm = FakeLLM(
        json_replies=[CLASSIFY, PLAN, EXP1, EXP2, j(sufficient=True, missing=[])],
        replies=[ANSWER],
    )
    search = FakeSearch([FULL, PART])
    events = await _run(llm, search)
    assert _steps(events) == [
        "classifying",
        "planning",
        "expanding",
        "searching",
        "evaluating",
        "answering",
    ]
    query, queries, hyde = search.many_calls[0]
    assert query == Q and queries == ["full-time leave", "part-time leave", "a", "b", "a", "b"]
    assert hyde == ["Full-time hyde.", "Part-time hyde."]
    assert [c[0] for c in llm.calls].count("complete") == 0  # no separate HyDE calls
    assert search.queries == []  # no L1 search
    done = _done(events)
    assert done.level == "l2" and done.loops == 0 and done.outcome == Outcome.ANSWERED
    assert [c.n for c in done.citations] == [1, 2]
    assert "[" not in "".join(e.text for e in events if isinstance(e, TokenEvent))
    # FR-ACC-12: every L2 search (first pass and retries) stays inside the turn's scope.
    assert search.filters and all(f.scope == SCOPE for f in search.filters)


@sync
async def test_ac_agl_02_simple_turn_stays_l1() -> None:
    llm = FakeLLM(
        json_replies=[j(intent="knowledge", complex=False)],
        replies=["A [1].\n<<OUTCOME: answered>>"],
    )
    search = FakeSearch([FULL])
    events = await _run(llm, search)
    assert search.many_calls == [] and search.queries == [Q]
    assert [c[0] for c in llm.calls] == ["json", "stream"]
    assert _done(events).level == "l1"


@sync
async def test_ac_agl_02_l2_disabled_stays_l1() -> None:
    llm = FakeLLM(json_replies=[CLASSIFY], replies=["A [1].\n<<OUTCOME: answered>>"])
    search = FakeSearch([FULL])
    await _run(llm, search, L2Params(enabled=False))
    assert search.many_calls == []


@sync
async def test_ac_agl_03_retry_capped_at_one_then_partial() -> None:
    insufficient = j(sufficient=False, missing=["part-time leave"])
    llm = FakeLLM(
        json_replies=[CLASSIFY, PLAN, EXP1, EXP2, insufficient, EXP, insufficient],
        replies=["Full-time get 24 days [1].\n<<OUTCOME: answered>>"],
    )
    search = FakeSearch(many=[[FULL], [FULL]])
    events = await _run(llm, search)
    steps = _steps(events)
    assert steps.count("retrying") == 1 and steps.count("evaluating") == 2  # D-0108
    assert len(search.many_calls) == 2
    assert search.many_calls[1][2] == []  # retries search without HyDE
    done = _done(events)
    assert done.loops == 1 and done.outcome == Outcome.PARTIAL  # BR-AGL-02
    answer_system = str(llm.calls[-1][1][0])
    assert "partial" in answer_system and "part-time leave" in answer_system  # D-0108 hint


@sync
async def test_fr_agl_06_retry_hits_merged() -> None:
    llm = FakeLLM(
        json_replies=[
            CLASSIFY,
            PLAN,
            EXP1,
            EXP2,
            j(sufficient=False, missing=["part-time"]),
            EXP,
            j(sufficient=True, missing=[]),
        ],
        replies=[ANSWER],
    )
    events = await _run(llm, FakeSearch(many=[[FULL], [PART]]))
    done = _done(events)
    assert done.loops == 1 and [c.title for c in done.citations] == ["Leave policy"] * 2
    assert {c.text for c in done.citations} == {FULL.text, PART.text}


@sync
async def test_ac_agl_04_plan_failure_falls_back_to_l1() -> None:
    llm = FakeLLM(json_replies=[CLASSIFY, "not json"], replies=["A [1].\n<<OUTCOME: answered>>"])
    search = FakeSearch([FULL])
    events = await _run(llm, search)
    assert search.many_calls == [] and search.queries == [Q]
    done = _done(events)
    assert done.level == "l1" and "l2:plan" in done.degraded


@sync
async def test_ac_agl_04_evaluate_failure_answers_with_hits() -> None:
    llm = FakeLLM(json_replies=[CLASSIFY, PLAN, EXP1, EXP2, "oops"], replies=[ANSWER])
    events = await _run(llm, FakeSearch([FULL, PART]))
    done = _done(events)
    assert "l2:evaluate" in done.degraded and done.outcome == Outcome.ANSWERED


@sync
async def test_ac_agl_04_hyde_failure_drops_hyde_only() -> None:
    llm = FakeLLM(
        json_replies=[CLASSIFY, PLAN, EXP, EXP, j(sufficient=True, missing=[])], replies=[ANSWER]
    )
    search = FakeSearch([FULL, PART])
    done = _done(await _run(llm, search))
    assert search.many_calls[0][2] == [] and "l2:hyde" in done.degraded and done.level == "l2"


@sync
async def test_enhance_failure_falls_back_to_l1() -> None:
    llm = FakeLLM(json_replies=[CLASSIFY, PLAN, EXP1, "bad"], replies=[ANSWER])
    search = FakeSearch([FULL])
    done = _done(await _run(llm, search))
    assert done.level == "l1" and "l2:enhance" in done.degraded and search.queries == [Q]


@sync
async def test_fr_agl_02_plan_clamped() -> None:
    llm = FakeLLM(
        json_replies=[
            CLASSIFY,
            j(subquestions=["a", "b", "c", "d", "e"]),
            j(sufficient=True, missing=[]),
        ],
        replies=[ANSWER],
    )
    search = FakeSearch([FULL])
    await _run(llm, search, L2.model_copy(update={"expansions": 0, "hyde": False}))
    assert search.many_calls[0][1] == ["a", "b", "c"]


@sync
async def test_br_agt_04_retrieval_down_in_l2() -> None:
    llm = FakeLLM(json_replies=[CLASSIFY, PLAN, EXP1, EXP2], replies=[])
    done = _done(await _run(llm, FakeSearch(down=True)))
    assert done.outcome == Outcome.RETRIEVAL_UNAVAILABLE


@sync
async def test_d0111_score_judge_no_llm_call_when_covered() -> None:
    llm = FakeLLM(json_replies=[CLASSIFY, PLAN, EXP1, EXP2], replies=[ANSWER])
    search = FakeSearch([FULL, PART], coverage=[[0.9, 0.8]])
    done = _done(await _run(llm, search))
    assert [c[0] for c in llm.calls].count("json") == 4  # classify, plan, 2 enhance; no judge
    assert search.coverage_calls == [["full-time leave", "part-time leave"]]
    assert done.loops == 0 and done.outcome == Outcome.ANSWERED


@sync
async def test_d0111_score_judge_retries_only_uncovered_part() -> None:
    llm = FakeLLM(
        json_replies=[CLASSIFY, PLAN, EXP1, EXP2, j(queries=["part-time annual leave"])],
        replies=[ANSWER],
    )
    search = FakeSearch(many=[[FULL], [FULL, PART]], coverage=[[0.9, 0.1], [0.9, 0.7]])
    events = await _run(llm, search)
    reformulate_prompt = str(llm.calls[4][1][-1])
    assert "part-time leave" in reformulate_prompt and "full-time leave" not in reformulate_prompt
    done = _done(events)
    assert done.loops == 1 and len(search.coverage_calls) == 2


@sync
async def test_d_0191_first_round_also_searches_the_message_as_typed() -> None:
    route = j(intent="follow_up", complex=True, query="leave by contract type")
    llm = FakeLLM(
        json_replies=[
            route,
            PLAN,
            EXP1,
            EXP2,
            j(sufficient=False, missing=["x"]),
            j(queries=["x2"]),
        ],
        replies=[ANSWER],
    )
    search = FakeSearch([FULL, PART])
    turn = TurnInput(
        tenant_id=T, message="and by contract?", recent=[HistoryTurn(role="user", content="Leave?")]
    )
    svc = AgentService(llm, search, l2=L2)
    [e async for e in svc.run_turn(turn)]
    assert search.many_calls[0][0] == "leave by contract type"
    assert search.many_calls[0][1][-1] == "and by contract?"
    assert "and by contract?" not in search.many_calls[1][1]  # the retry is for missing parts
