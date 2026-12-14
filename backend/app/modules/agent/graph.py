"""L1 agent graph (FR-AGT-11): classify -> small talk | decline | rewrite -> retrieve -> answer.

Nodes push user-facing events through LangGraph's custom stream writer; the final state carries
intent, outcome, answer and internal citations. Spec 009 adds L2 nodes on the same state.
"""

import logging
from collections.abc import Sequence
from typing import Any, Protocol, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.core.ai.llm import LLM, ChatMessage, LLMBadOutput, LLMUnavailable
from app.modules.agent import prompts
from app.modules.agent.schemas import (
    AgentCitation,
    Intent,
    L2Params,
    Outcome,
    StepEvent,
    TokenEvent,
    TurnInput,
)
from app.modules.agent.stream_filter import AnswerFilter
from app.modules.retrieval.schemas import Hit, SearchFilters, SearchResult
from app.modules.retrieval.service import SearchUnavailable

logger = logging.getLogger(__name__)


class Search(Protocol):
    async def search(self, tenant_id: Any, query: str, filters: SearchFilters) -> SearchResult: ...

    async def search_many(
        self,
        tenant_id: Any,
        query: str,
        queries: Sequence[str],
        hyde: Sequence[str],
        filters: SearchFilters,
    ) -> SearchResult: ...


class State(TypedDict, total=False):
    turn: TurnInput
    intent: Intent
    query: str | None
    hits: list[Hit]
    degraded: list[str]
    outcome: Outcome | None
    answer: str
    citations: list[AgentCitation]
    complex: bool
    level: str
    subquestions: list[str]
    queries: list[str]
    hyde: list[str]
    loops: int
    missing: list[str]
    insufficient: bool


def _recent(turn: TurnInput) -> list[tuple[str, str]]:
    return [(t.role, t.content) for t in turn.recent]


def _emit(event: StepEvent | TokenEvent) -> None:
    get_stream_writer()(event)


def build_graph(
    llm: LLM,
    search: Search,
    answer_max_tokens: int | None = None,
    l2: L2Params | None = None,
    final_k: int = 8,
) -> Any:
    l2 = l2 or L2Params(enabled=False)

    async def classify(state: State) -> State:
        _emit(StepEvent(name="classifying"))
        turn = state["turn"]
        msgs = [
            ChatMessage("system", prompts.CLASSIFY_SYSTEM),
            ChatMessage(
                "user",
                f"{prompts.history_block(turn.summary, _recent(turn))}\n\n"
                f"Latest message:\n{turn.message}",
            ),
        ]
        try:
            for attempt in range(2):  # one retry on invalid JSON, then default (edge cases)
                try:
                    out = await llm.complete_json(msgs, prompts.Classification, max_tokens=60)
                    return {"intent": out.intent, "complex": out.complex}
                except LLMBadOutput:
                    logger.warning("agent classify invalid output attempt=%d", attempt + 1)
            return {"intent": Intent.KNOWLEDGE}
        except LLMUnavailable:
            return {"intent": Intent.KNOWLEDGE, "outcome": Outcome.LLM_UNAVAILABLE}

    async def small_talk(state: State) -> State:
        turn = state["turn"]
        msgs = [
            ChatMessage("system", prompts.SMALL_TALK_SYSTEM),
            *[ChatMessage(r, c) for r, c in _recent(turn)[-4:]],  # type: ignore[arg-type]
            ChatMessage("user", turn.message),
        ]
        f = AnswerFilter()  # D-0101: no marker reaches the user, even from small talk
        try:
            async for piece in llm.stream(msgs, max_tokens=120):
                if out := f.feed(piece):
                    _emit(TokenEvent(text=out))
        except LLMUnavailable:
            return {"outcome": Outcome.LLM_UNAVAILABLE, "answer": f.answer}
        if tail := f.finish():
            _emit(TokenEvent(text=tail))
        return {"outcome": None, "answer": f.answer}

    async def decline(state: State) -> State:
        _emit(TokenEvent(text=prompts.DECLINE_TEXT))
        return {"outcome": None, "answer": prompts.DECLINE_TEXT}

    async def rewrite(state: State) -> State:
        turn = state["turn"]
        if not turn.recent and not turn.summary:
            return {"query": turn.message}  # nothing to resolve against
        _emit(StepEvent(name="rewriting"))
        msgs = [
            ChatMessage("system", prompts.REWRITE_SYSTEM),
            ChatMessage(
                "user",
                f"{prompts.history_block(turn.summary, _recent(turn))}\n\n"
                f"Latest message:\n{turn.message}",
            ),
        ]
        try:
            query = (await llm.complete(msgs, max_tokens=100)).strip().strip('"')
        except LLMUnavailable:
            return {"outcome": Outcome.LLM_UNAVAILABLE}
        return {"query": query or turn.message}

    async def retrieve(state: State) -> State:
        _emit(StepEvent(name="searching"))
        try:
            result = await search.search(
                state["turn"].tenant_id, state["query"] or state["turn"].message, SearchFilters()
            )
        except SearchUnavailable:
            _emit(TokenEvent(text=prompts.RETRIEVAL_DOWN_TEXT))
            return {
                "outcome": Outcome.RETRIEVAL_UNAVAILABLE,
                "answer": prompts.RETRIEVAL_DOWN_TEXT,
            }
        if not result.hits:
            _emit(TokenEvent(text=prompts.NO_INFO_TEXT))
            return {
                "hits": [],
                "degraded": [*state.get("degraded", []), *result.degraded],
                "outcome": Outcome.NO_INFO,
                "answer": prompts.NO_INFO_TEXT,
            }
        return {"hits": result.hits, "degraded": [*state.get("degraded", []), *result.degraded]}

    async def answer(state: State) -> State:
        _emit(StepEvent(name="answering"))
        turn, hits = state["turn"], state["hits"]
        passages = [(i, h.citation.title, h.text) for i, h in enumerate(hits, start=1)]
        msgs = [
            ChatMessage(
                "system",
                f"{prompts.ANSWER_SYSTEM}\n\nContext:\n{prompts.context_block(passages)}",
            ),
            ChatMessage(
                "user",
                f"{prompts.history_block(turn.summary, _recent(turn))}\n\n"
                f"Question:\n{state.get('query') or turn.message}",
            ),
        ]
        f = AnswerFilter()
        try:
            async for piece in llm.stream(msgs, max_tokens=answer_max_tokens):
                if out := f.feed(piece):
                    _emit(TokenEvent(text=out))
        except LLMUnavailable:
            return {"outcome": Outcome.LLM_UNAVAILABLE, "answer": f.answer}
        if tail := f.finish():
            _emit(TokenEvent(text=tail))
        cited = f.cited(len(hits))
        citations = [_cite(n, hits[n - 1]) for n in cited]
        outcome = _outcome(f.outcome_label(), f.answer)
        if state.get("insufficient") and outcome == Outcome.ANSWERED:
            outcome = Outcome.PARTIAL  # BR-AGL-02: evidence judged incomplete after retries
        return {
            "outcome": outcome,
            "answer": f.answer,
            "citations": citations,
        }

    def _degrade(state: State, what: str) -> list[str]:
        logger.warning("agent l2 degraded node=%s", what)
        return [*state.get("degraded", []), f"l2:{what}"]

    def _question(state: State) -> str:
        return state.get("query") or state["turn"].message

    async def plan(state: State) -> State:
        _emit(StepEvent(name="planning"))
        n = l2.max_subquestions
        msgs = [
            ChatMessage("system", prompts.PLAN_SYSTEM.format(n=n)),
            ChatMessage("user", _question(state)),
        ]
        try:
            out = await llm.complete_json(msgs, prompts.Plan, max_tokens=200)
        except (LLMUnavailable, LLMBadOutput):
            return {"level": "l1", "degraded": _degrade(state, "plan")}  # BR-AGL-03
        subs = [q.strip() for q in out.subquestions if q.strip()][:n] or [_question(state)]
        return {"level": "l2", "subquestions": subs, "loops": 0}

    async def enhance(state: State) -> State:
        _emit(StepEvent(name="expanding"))
        subs = state["subquestions"]
        queries: list[str] = list(subs)
        hyde: list[str] = []
        degraded = list(state.get("degraded", []))
        try:
            for q in subs:
                if l2.expansions:
                    out = await llm.complete_json(
                        [
                            ChatMessage("system", prompts.EXPAND_SYSTEM.format(n=l2.expansions)),
                            ChatMessage("user", q),
                        ],
                        prompts.Expansions,
                        max_tokens=150,
                    )
                    queries += [x.strip() for x in out.queries[: l2.expansions] if x.strip()]
        except (LLMUnavailable, LLMBadOutput):
            return {"level": "l1", "degraded": _degrade(state, "enhance")}
        if l2.hyde:
            try:
                for q in subs:
                    text = await llm.complete(
                        [ChatMessage("system", prompts.HYDE_SYSTEM), ChatMessage("user", q)],
                        max_tokens=120,
                    )
                    if text.strip():
                        hyde.append(text.strip())
            except LLMUnavailable:
                hyde = []  # BR-AGL-03: HyDE failure only drops HyDE
                degraded.append("l2:hyde")
        return {"queries": queries, "hyde": hyde, "degraded": degraded}

    async def retrieve_many(state: State) -> State:
        _emit(StepEvent(name="searching"))
        try:
            result = await search.search_many(
                state["turn"].tenant_id,
                _question(state),
                state.get("queries", []),
                state.get("hyde", []),
                SearchFilters(),
            )
        except SearchUnavailable:
            _emit(TokenEvent(text=prompts.RETRIEVAL_DOWN_TEXT))
            return {
                "outcome": Outcome.RETRIEVAL_UNAVAILABLE,
                "answer": prompts.RETRIEVAL_DOWN_TEXT,
            }
        hits = _merge(state.get("hits", []), result.hits, final_k)
        degraded = [*state.get("degraded", []), *result.degraded]
        if not hits:
            _emit(TokenEvent(text=prompts.NO_INFO_TEXT))
            return {
                "hits": [],
                "degraded": degraded,
                "outcome": Outcome.NO_INFO,
                "answer": prompts.NO_INFO_TEXT,
            }
        return {"hits": hits, "degraded": degraded}

    async def evaluate(state: State) -> State:
        _emit(StepEvent(name="evaluating"))
        passages = [(i, h.citation.title, h.text) for i, h in enumerate(state["hits"], start=1)]
        msgs = [
            ChatMessage("system", prompts.EVALUATE_SYSTEM),
            ChatMessage(
                "user",
                f"Question:\n{_question(state)}\n\nPassages:\n{prompts.context_block(passages)}",
            ),
        ]
        try:
            out = await llm.complete_json(msgs, prompts.Evidence, max_tokens=200)
        except (LLMUnavailable, LLMBadOutput):
            return {"insufficient": False, "degraded": _degrade(state, "evaluate")}
        missing = [m.strip() for m in out.missing if m.strip()]
        return {"insufficient": not out.sufficient, "missing": missing}

    async def reformulate(state: State) -> State:
        _emit(StepEvent(name="retrying"))
        loops = state.get("loops", 0) + 1
        missing = state.get("missing") or [_question(state)]
        msgs = [
            ChatMessage("system", prompts.REFORMULATE_SYSTEM.format(n=l2.max_subquestions)),
            ChatMessage(
                "user",
                f"Question:\n{_question(state)}\n\nMissing:\n" + "\n".join(missing),
            ),
        ]
        try:
            out = await llm.complete_json(msgs, prompts.Expansions, max_tokens=150)
        except (LLMUnavailable, LLMBadOutput):
            return {"loops": loops, "degraded": _degrade(state, "reformulate"), "queries": []}
        queries = [q.strip() for q in out.queries if q.strip()][: l2.max_subquestions]
        return {"loops": loops, "queries": queries or missing, "hyde": []}

    def after_rewrite(state: State) -> str:
        if state.get("outcome") is not None:
            return END
        if (
            l2.enabled
            and state.get("complex")
            and state["intent"]
            in (
                Intent.KNOWLEDGE,
                Intent.FOLLOW_UP,
            )
        ):
            return "plan"
        return "retrieve"

    def after_l2_step(nxt: str) -> Any:
        def route(state: State) -> str:
            return "retrieve" if state.get("level") == "l1" else nxt  # L1 fallback

        return route

    def after_retrieve_many(state: State) -> str:
        return END if state.get("outcome") is not None else "evaluate"

    def after_evaluate(state: State) -> str:
        if state.get("insufficient") and state.get("loops", 0) < l2.max_retries:
            return "reformulate"
        return "answer"

    def after_reformulate(state: State) -> str:
        return "retrieve_many" if state.get("queries") else "answer"

    def after_classify(state: State) -> str:
        if state.get("outcome") == Outcome.LLM_UNAVAILABLE:
            return END
        return {
            Intent.SMALL_TALK: "small_talk",
            Intent.OUT_OF_SCOPE: "decline",
        }.get(state["intent"], "rewrite")

    def stop_if_done(nxt: str) -> Any:
        def route(state: State) -> str:
            return END if state.get("outcome") is not None else nxt

        return route

    g = StateGraph(State)
    g.add_node("classify", classify)
    g.add_node("small_talk", small_talk)
    g.add_node("decline", decline)
    g.add_node("rewrite", rewrite)
    g.add_node("retrieve", retrieve)
    g.add_node("answer", answer)
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", after_classify, ["small_talk", "decline", "rewrite", END])
    g.add_edge("small_talk", END)
    g.add_edge("decline", END)
    g.add_node("plan", plan)
    g.add_node("enhance", enhance)
    g.add_node("retrieve_many", retrieve_many)
    g.add_node("evaluate", evaluate)
    g.add_node("reformulate", reformulate)
    g.add_conditional_edges("rewrite", after_rewrite, ["plan", "retrieve", END])
    g.add_conditional_edges("plan", after_l2_step("enhance"), ["enhance", "retrieve"])
    g.add_conditional_edges(
        "enhance", after_l2_step("retrieve_many"), ["retrieve_many", "retrieve"]
    )
    g.add_conditional_edges("retrieve_many", after_retrieve_many, ["evaluate", END])
    g.add_conditional_edges("evaluate", after_evaluate, ["reformulate", "answer"])
    g.add_conditional_edges("reformulate", after_reformulate, ["retrieve_many", "answer"])
    g.add_conditional_edges("retrieve", stop_if_done("answer"), ["answer", END])
    g.add_edge("answer", END)
    return g.compile()


def _outcome(label: str | None, answer: str) -> Outcome:
    allowed = {Outcome.ANSWERED, Outcome.PARTIAL, Outcome.NO_INFO, Outcome.CONFLICTING}
    if label in {o.value for o in allowed}:
        return Outcome(label)
    if prompts.NO_INFO_TEXT[:40].lower() in answer.lower():
        return Outcome.NO_INFO
    return Outcome.ANSWERED


def _cite(n: int, hit: Hit) -> AgentCitation:
    c, rerank = hit.citation, hit.scores.rerank
    return AgentCitation(
        n=n,
        document_id=c.document_id,
        title=c.title,
        filename=c.filename,
        version=c.version,
        section=c.section,
        page_start=c.page_start,
        page_end=c.page_end,
        score=rerank if rerank is not None else hit.scores.rrf,
        text=hit.text,
    )


def _merge(old: list[Hit], new: list[Hit], cap: int) -> list[Hit]:
    """FR-AGL-06: union of earlier and new hits, deduplicated; interleaved so a retry's hits for
    the missing parts are not all cut by the cap."""
    seen: set[tuple[Any, int, str]] = set()
    out: list[Hit] = []
    for pair in zip(old, new, strict=False):
        for h in pair:
            _add(h, seen, out)
    for h in [*old[len(new) :], *new[len(old) :]]:
        _add(h, seen, out)
    return out[:cap]


def _add(h: Hit, seen: set[tuple[Any, int, str]], out: list[Hit]) -> None:
    key = (h.citation.document_id, h.citation.version, h.text)
    if key not in seen:
        seen.add(key)
        out.append(h)
