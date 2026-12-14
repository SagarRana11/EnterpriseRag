"""Spec 009 agent seam: L2 paths of `AgentService.run_turn` with a fake LLM and fake search
(FR-AGL-01..08, BR-AGL-01..04, AC-AGL-01..04)."""

import json
import uuid

from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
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
L2 = L2Params(enabled=True, max_subquestions=3, max_retries=2, expansions=2, hyde=True)
FULL, PART = make_hit("Full-time staff get 24 days."), make_hit("Part-time staff get pro rata.")
ANSWER = "Full-time get 24 days [1]; part-time pro rata [2].\n<<OUTCOME: answered>>"


def j(**kw: object) -> str:
    return json.dumps(kw)


CLASSIFY = j(intent="knowledge", complex=True)
PLAN = j(subquestions=["full-time leave", "part-time leave"])
EXP = j(queries=["a", "b"])


async def _run(llm: FakeLLM, search: FakeSearch, l2: L2Params = L2) -> list[AgentEvent]:
    svc = AgentService(llm, search, l2=l2)
    return [e async for e in svc.run_turn(TurnInput(tenant_id=T, message=Q))]


def _steps(events: list[AgentEvent]) -> list[str]:
    return [e.name for e in events if isinstance(e, StepEvent)]


def _done(events: list[AgentEvent]) -> DoneEvent:
    assert isinstance(events[-1], DoneEvent)
    return events[-1]


@sync
async def test_ac_agl_01_complex_turn_full_l2_path() -> None:
    llm = FakeLLM(
        json_replies=[CLASSIFY, PLAN, EXP, EXP, j(sufficient=True, missing=[])],
        replies=["Full-time hyde.", "Part-time hyde.", ANSWER],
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
    assert search.queries == []  # no L1 search
    done = _done(events)
    assert done.level == "l2" and done.loops == 0 and done.outcome == Outcome.ANSWERED
    assert [c.n for c in done.citations] == [1, 2]
    assert "[" not in "".join(e.text for e in events if isinstance(e, TokenEvent))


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
async def test_ac_agl_03_retries_capped_at_two_then_partial() -> None:
    insufficient = j(sufficient=False, missing=["part-time leave"])
    llm = FakeLLM(
        json_replies=[CLASSIFY, PLAN, EXP, EXP, insufficient, EXP, insufficient, EXP, insufficient],
        replies=["h1", "h2", "Full-time get 24 days [1].\n<<OUTCOME: answered>>"],
    )
    search = FakeSearch(many=[[FULL], [FULL], [FULL]])
    events = await _run(llm, search)
    steps = _steps(events)
    assert steps.count("retrying") == 2 and steps.count("evaluating") == 3
    assert len(search.many_calls) == 3
    assert search.many_calls[1][2] == []  # retries search without HyDE
    done = _done(events)
    assert done.loops == 2 and done.outcome == Outcome.PARTIAL  # BR-AGL-02


@sync
async def test_fr_agl_06_retry_hits_merged() -> None:
    llm = FakeLLM(
        json_replies=[
            CLASSIFY,
            PLAN,
            EXP,
            EXP,
            j(sufficient=False, missing=["part-time"]),
            EXP,
            j(sufficient=True, missing=[]),
        ],
        replies=["h1", "h2", ANSWER],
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
    llm = FakeLLM(json_replies=[CLASSIFY, PLAN, EXP, EXP, "oops"], replies=["h1", "h2", ANSWER])
    events = await _run(llm, FakeSearch([FULL, PART]))
    done = _done(events)
    assert "l2:evaluate" in done.degraded and done.outcome == Outcome.ANSWERED


@sync
async def test_ac_agl_04_hyde_failure_drops_hyde_only() -> None:
    class HydeFails(FakeLLM):
        async def complete(self, messages, max_tokens=None):  # type: ignore[no-untyped-def]
            from app.core.ai.llm import LLMUnavailable

            raise LLMUnavailable

    llm = HydeFails(
        json_replies=[CLASSIFY, PLAN, EXP, EXP, j(sufficient=True, missing=[])], replies=[ANSWER]
    )
    search = FakeSearch([FULL, PART])
    done = _done(await _run(llm, search))
    assert search.many_calls[0][2] == [] and "l2:hyde" in done.degraded and done.level == "l2"


@sync
async def test_fr_agl_02_plan_clamped() -> None:
    llm = FakeLLM(
        json_replies=[
            CLASSIFY,
            j(subquestions=["a", "b", "c", "d", "e"]),
            EXP,
            EXP,
            EXP,
            j(sufficient=True, missing=[]),
        ],
        replies=["h", "h", "h", ANSWER],
    )
    search = FakeSearch([FULL])
    await _run(llm, search, L2.model_copy(update={"expansions": 0, "hyde": False}))
    assert search.many_calls[0][1] == ["a", "b", "c"]


@sync
async def test_br_agt_04_retrieval_down_in_l2() -> None:
    llm = FakeLLM(json_replies=[CLASSIFY, PLAN, EXP, EXP], replies=["h1", "h2"])
    done = _done(await _run(llm, FakeSearch(down=True)))
    assert done.outcome == Outcome.RETRIEVAL_UNAVAILABLE
