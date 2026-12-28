"""D-0167, D-0190: passages under `min_score` reach the answer LLM only to fill `min_chunks`."""

import json
import uuid

from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    L2Params,
    Outcome,
    TraceEvent,
    TurnInput,
)
from app.modules.agent.service import AgentService
from app.modules.retrieval.schemas import Hit
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync

T = uuid.UUID("00000000-0000-0000-0000-000000000001")
SIMPLE = '{"intent": "knowledge"}'
COMPLEX = '{"intent": "knowledge", "complex": true}'
ANSWER = "60% [1].\n<<OUTCOME: answered>>"


def _hit(text: str, rerank: float | None) -> Hit:
    h = make_hit(text)
    return h.model_copy(
        update={"scores": h.scores.model_copy(update={"rerank": rerank, "rrf": 0.016})}
    )


async def _run(
    llm: FakeLLM, search: FakeSearch, l2: L2Params | None = None, min_chunks: int = 0
) -> list[AgentEvent]:
    svc = AgentService(llm, search, l2=l2, min_score=0.4, min_chunks=min_chunks)
    return [e async for e in svc.run_turn(TurnInput(tenant_id=T, message="LAP cap?"))]


def _done(events: list[AgentEvent]) -> DoneEvent:
    assert isinstance(events[-1], DoneEvent)
    return events[-1]


def _prompt(llm: FakeLLM) -> str:
    return " ".join(str(m) for kind, msgs in llm.calls if kind == "stream" for m in msgs)


@sync
async def test_d_0167_low_scores_left_out_and_limit_is_inclusive() -> None:
    llm = FakeLLM(json_replies=[SIMPLE], replies=[ANSWER])
    hits = [_hit("strong", 0.89), _hit("edge", 0.4), _hit("feeble", 0.39)]
    events = await _run(llm, FakeSearch(hits))
    assert _done(events).outcome == Outcome.ANSWERED
    prompt = _prompt(llm)
    assert "strong" in prompt and "edge" in prompt and "feeble" not in prompt
    (trace,) = [e for e in events if isinstance(e, TraceEvent) and e.node == "retrieve"]
    assert len(trace.data["hits"]) == 2
    assert (trace.data["below_min_score"], trace.data["min_score"]) == (1, 0.4)


@sync
async def test_d_0167_nothing_above_limit_gives_no_info_without_answer_call() -> None:
    llm = FakeLLM(json_replies=[SIMPLE])
    done = _done(await _run(llm, FakeSearch([_hit("feeble", 0.1)])))
    assert done.outcome == Outcome.NO_INFO
    assert [kind for kind, _ in llm.calls] == ["json"]


@sync
async def test_d_0167_hits_kept_when_reranker_is_down() -> None:
    llm = FakeLLM(json_replies=[SIMPLE], replies=[ANSWER])
    done = _done(await _run(llm, FakeSearch([_hit("unscored", None)])))
    assert done.outcome == Outcome.ANSWERED and "unscored" in _prompt(llm)


L2 = L2Params(enabled=True, max_retries=1, expansions=0, hyde=False)
PLAN = json.dumps({"subquestions": ["LAP cap"]})


@sync
async def test_d_0167_l2_retries_when_first_round_is_only_weak() -> None:
    llm = FakeLLM(json_replies=[COMPLEX, PLAN, '{"queries": ["LAP LTV"]}'], replies=[ANSWER])
    search = FakeSearch(
        many=[[_hit("feeble", 0.1)], [_hit("strong", 0.8)]], coverage=[[0.0], [0.8]]
    )
    done = _done(await _run(llm, search, L2))
    assert done.outcome == Outcome.ANSWERED and done.loops == 1
    assert "strong" in _prompt(llm) and "feeble" not in _prompt(llm)


@sync
async def test_d_0167_l2_still_weak_after_retry_or_failed_reformulate_is_no_info() -> None:
    for reformulated in ('{"queries": ["LAP LTV"]}', "not json"):
        llm = FakeLLM(json_replies=[COMPLEX, PLAN, reformulated])
        search = FakeSearch(many=[[_hit("feeble", 0.1)]], coverage=[[0.0]])
        done = _done(await _run(llm, search, L2))
        assert done.outcome == Outcome.NO_INFO
        assert "stream" not in [kind for kind, _ in llm.calls]


@sync
async def test_d_0190_best_low_scores_fill_the_minimum() -> None:
    """Search order is kept; hits past the minimum are left out."""
    scores = [0.72, 0.1, 0.3, 0.05, 0.25, 0.2, 0.15, 0.01]
    llm = FakeLLM(json_replies=[SIMPLE], replies=[ANSWER])
    hits = [_hit(f"text{i}", s) for i, s in enumerate(scores)]
    events = await _run(llm, FakeSearch(hits), min_chunks=5)
    (trace,) = [e for e in events if isinstance(e, TraceEvent) and e.node == "retrieve"]
    assert [h["score"] for h in trace.data["hits"]] == [0.72, 0.3, 0.25, 0.2, 0.15]
    assert trace.data["below_min_score"] == 3
    assert "text2" in _prompt(llm) and "text1" not in _prompt(llm)


@sync
async def test_d_0190_all_hits_go_when_fewer_than_the_minimum_are_found() -> None:
    llm = FakeLLM(json_replies=[SIMPLE], replies=[ANSWER])
    events = await _run(llm, FakeSearch([_hit("one", 0.2), _hit("two", 0.1)]), min_chunks=5)
    assert _done(events).outcome == Outcome.ANSWERED
    assert "one" in _prompt(llm) and "two" in _prompt(llm)


@sync
async def test_d_0190_more_than_the_minimum_go_when_they_score_enough() -> None:
    llm = FakeLLM(json_replies=[SIMPLE], replies=[ANSWER])
    hits = [_hit(f"good{i}", 0.5) for i in range(7)] + [_hit("feeble", 0.3)]
    events = await _run(llm, FakeSearch(hits), min_chunks=5)
    (trace,) = [e for e in events if isinstance(e, TraceEvent) and e.node == "retrieve"]
    assert (len(trace.data["hits"]), trace.data["below_min_score"]) == (7, 1)


@sync
async def test_d_0190_l2_retry_hits_are_not_pushed_out_by_weak_first_round() -> None:
    llm = FakeLLM(json_replies=[COMPLEX, PLAN, '{"queries": ["LAP LTV"]}'], replies=[ANSWER])
    first = [_hit(f"feeble{i}", 0.1) for i in range(8)]
    second = [_hit(f"strong{i}", 0.8) for i in range(7)]
    search = FakeSearch(many=[first, second], coverage=[[0.0], [0.8]])
    events = await _run(llm, search, L2, min_chunks=5)
    traces = [e for e in events if isinstance(e, TraceEvent) and e.node == "retrieve_many"]
    assert len(traces[0].data["hits"]) == 5
    sent = [h["snippet"] for h in traces[1].data["hits"]]
    assert sorted(sent) == [h.text for h in second]
