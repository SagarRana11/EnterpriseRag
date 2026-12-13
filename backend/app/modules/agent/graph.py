"""L1 agent graph (FR-AGT-11): classify -> small talk | decline | rewrite -> retrieve -> answer.

Nodes push user-facing events through LangGraph's custom stream writer; the final state carries
intent, outcome, answer and internal citations. Spec 009 adds L2 nodes on the same state.
"""

import logging
from typing import Any, Protocol, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.core.ai.llm import LLM, ChatMessage, LLMBadOutput, LLMUnavailable
from app.modules.agent import prompts
from app.modules.agent.schemas import (
    AgentCitation,
    Intent,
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


class State(TypedDict, total=False):
    turn: TurnInput
    intent: Intent
    query: str | None
    hits: list[Hit]
    degraded: list[str]
    outcome: Outcome | None
    answer: str
    citations: list[AgentCitation]


def _recent(turn: TurnInput) -> list[tuple[str, str]]:
    return [(t.role, t.content) for t in turn.recent]


def _emit(event: StepEvent | TokenEvent) -> None:
    get_stream_writer()(event)


def build_graph(llm: LLM, search: Search, answer_max_tokens: int | None = None) -> Any:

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
                    out = await llm.complete_json(msgs, prompts.Classification, max_tokens=50)
                    return {"intent": out.intent}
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
                "degraded": list(result.degraded),
                "outcome": Outcome.NO_INFO,
                "answer": prompts.NO_INFO_TEXT,
            }
        return {"hits": result.hits, "degraded": list(result.degraded)}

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
        return {
            "outcome": _outcome(f.outcome_label(), f.answer),
            "answer": f.answer,
            "citations": citations,
        }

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
    g.add_conditional_edges("rewrite", stop_if_done("retrieve"), ["retrieve", END])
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
