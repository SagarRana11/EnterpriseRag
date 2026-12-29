"""L1 agent graph (FR-AGT-11): classify -> small talk | decline | rewrite -> retrieve -> answer;
with `sources`, rewrite -> lookup -> retrieve when the question needs one (specs 018, 019).

Nodes push user-facing events through LangGraph's custom stream writer; the final state carries
intent, outcome, answer and internal citations. Spec 009 adds L2 nodes on the same state.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from typing import Any, Protocol, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.core import tracing
from app.core.ai.llm import LLM, ChatMessage, LLMBadOutput, LLMUnavailable
from app.modules.access.schemas import Scope
from app.modules.agent import prompts
from app.modules.agent.schemas import (
    AgentCitation,
    Intent,
    L2Params,
    Outcome,
    SourceKind,
    StepEvent,
    TokenEvent,
    TraceEvent,
    TurnInput,
)
from app.modules.agent.stream_filter import AnswerFilter
from app.modules.guardrails.schemas import OutputDecision, RailDecision, TurnContext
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

    async def coverage(
        self, tenant_id: Any, queries: Sequence[str], texts: Sequence[str]
    ) -> list[float] | None: ...


class EvidenceSource(Protocol):
    """A second way to find evidence (`tables.service`, `graphrag.service`). Hits are already
    checked against the scope; it raises when it cannot work."""

    async def available(self, tenant_id: Any, scope: Scope) -> bool: ...

    async def answer(self, tenant_id: Any, question: str, scope: Scope) -> list[Hit]: ...


_SOURCE_STEPS: dict[SourceKind, StepEvent] = {
    SourceKind.TABLE: StepEvent(name="querying_tables"),
    SourceKind.GRAPH: StepEvent(name="exploring_graph"),
}


class State(TypedDict, total=False):
    turn: TurnInput
    intent: Intent
    query: str | None
    hits: list[Hit]
    needs: list[SourceKind]
    # Kept apart from `hits`: never cut by the score threshold, the merge or the cap.
    evidence: list[Hit]
    evidence_from: list[SourceKind]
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


def _passages(state: State) -> list[Hit]:
    """Everything the answer may use; the citation numbers index this list."""
    return [*state.get("evidence", []), *state.get("hits", [])]


def _recent(turn: TurnInput) -> list[tuple[str, str]]:
    # A turn that failed before any text is stored empty; some LLM APIs refuse such a message.
    return [(t.role, t.content) for t in turn.recent if t.content.strip()]


def _emit(event: StepEvent | TokenEvent | TraceEvent) -> None:
    get_stream_writer()(event)


_span: ContextVar[tracing.Step | None] = ContextVar("agent_node_span", default=None)


def _trace(node: str, *, full_hits: Sequence[Hit] | None = None, **data: Any) -> None:
    """Spec 010: one event to the Admin stream, and the same decision as the Langfuse node
    span's output (content-gated, FR-TRC-02), there with full chunk text."""
    _emit(TraceEvent(node=node, data=data))
    span = _span.get()
    if span is None:
        return

    def output() -> dict[str, Any]:
        if full_hits is None:
            return data
        return {
            **data,
            "hits": [{**_hit_view(i, h), "text": h.text} for i, h in enumerate(full_hits, 1)],
        }

    warn = data.get("error") or data.get("fallback") or data.get("hyde_dropped")
    span.record(output=output)
    if warn:
        span.update(level="WARNING", status_message=str(warn))


def _llm_failed(answer: str) -> None:
    """The node returns instead of raising, so its Langfuse span is told here (FR-TRC-09)."""
    if span := _span.get():
        span.update(
            output={"error": "llm_unavailable", "answer": answer},
            level="WARNING",
            status_message="llm_unavailable",
        )


def _node_input(name: str, state: State) -> dict[str, Any]:
    """What the node starts from, for its Langfuse span."""
    turn = state["turn"]
    question = state.get("query") or turn.message
    loop = state.get("loops", 0)
    match name:
        case "classify" | "rewrite" | "small_talk" | "decline":
            return {
                "message": turn.message,
                "summary": turn.summary,
                "recent": [t.model_dump() for t in turn.recent],
            }
        case "plan":
            return {"question": question}
        case "enhance":
            return {"subquestions": state.get("subquestions", [])}
        case "lookup":
            return {"question": question, "sources": [k.value for k in state.get("needs", [])]}
        case "retrieve":
            return {"query": question}
        case "retrieve_many":
            return {
                "question": question,
                "loop": loop,
                "queries": state.get("queries", []),
                "hyde": state.get("hyde", []),
                "hits_so_far": len(state.get("hits", [])),
            }
        case "evaluate":
            return {"question": question, "loop": loop, "passages": len(_passages(state))}
        case "reformulate":
            return {"question": question, "loop": loop, "missing": state.get("missing", [])}
        case "answer":
            return {
                "question": question,
                "passages": len(_passages(state)),
                "insufficient": state.get("insufficient", False),
            }
    return {}


def _spanned(name: str, fn: Callable[[State], Awaitable[State]]) -> Any:
    """Each graph node is a child span of `agent.turn` in Langfuse; its LLM generations nest
    under it."""

    async def run(state: State) -> State:
        with tracing.step(f"agent.{name}") as span:
            token = _span.set(span)
            try:
                span.record(
                    input=lambda: _node_input(name, state),
                    metadata=lambda: {"node": name, "level": state.get("level")},
                )
                return await fn(state)
            finally:
                _span.reset(token)

    return run


SNIPPET_CHARS = 300  # FR-ATR-02


def _hit_view(n: int, h: Hit) -> dict[str, Any]:
    c, rerank = h.citation, h.scores.rerank
    return {
        "n": n,
        "document_id": str(c.document_id),
        "title": c.title,
        "page_start": c.page_start,
        "page_end": c.page_end,
        "section": c.section,
        "score": rerank if rerank is not None else h.scores.rrf,
        "snippet": h.text[:SNIPPET_CHARS],
    }


def _hits_view(hits: Sequence[Hit]) -> list[dict[str, Any]]:
    return [_hit_view(i, h) for i, h in enumerate(hits, start=1)]


class Guard(Protocol):
    """The `guardrails.service.GuardrailsService` calls the agent makes (spec 012)."""

    async def check_input(
        self, ctx: TurnContext, text: str, previous_user_turns: Sequence[str] = ()
    ) -> RailDecision: ...

    async def check_output(self, ctx: TurnContext, text: str) -> OutputDecision: ...


def turn_context(turn: TurnInput) -> TurnContext:
    return TurnContext(turn.tenant_id, turn.user_id, turn.conversation_id)


def _as_typed(state: State) -> list[str]:
    """D-0191: the user's own words, when the search query is a rewrite of them. A rewrite can
    lose the wording that finds the passage, so both are searched."""
    message, query = state["turn"].message, state.get("query")
    return [message] if query and query.strip().lower() != message.strip().lower() else []


def _select(
    hits: Sequence[Hit], min_score: float, min_chunks: int, cap: int
) -> tuple[list[Hit], int]:
    """The passages for the LLM, in their given order, and how many a low score left out.
    D-0190: the best hits under `min_score` fill up to `min_chunks` places; the rest are dropped
    (D-0167). A hit without a rerank score is never low: RRF scores are on another scale."""
    low = {
        i: h.scores.rerank
        for i, h in enumerate(hits)
        if h.scores.rerank is not None and h.scores.rerank < min_score
    }
    keep = [i for i in range(len(hits)) if i not in low][:cap]
    fill = sorted(low, key=lambda i: -low[i])[: max(0, min(min_chunks, cap) - len(keep))]
    return [hits[i] for i in sorted([*keep, *fill])], len(low) - len(fill)


def build_graph(
    llm: LLM,
    search: Search,
    answer_max_tokens: int | None = None,
    l2: L2Params | None = None,
    final_k: int = 8,
    fast_llm: LLM | None = None,
    guard: Guard | None = None,
    min_score: float = 0.0,
    sources: Mapping[SourceKind, EvidenceSource] | None = None,
    min_chunks: int = 0,
) -> Any:
    sources = sources or {}
    l2 = l2 or L2Params(enabled=False)
    ctl = fast_llm or llm  # control calls (route, plan, enhance, judge); answers use `llm`

    def _route(intent: Intent, complex_: bool) -> str:
        if intent in (Intent.SMALL_TALK, Intent.OUT_OF_SCOPE):
            return intent.value
        return "l2" if l2.enabled and complex_ else "l1"

    async def _offered(turn: TurnInput) -> list[SourceKind]:
        """Sources this caller can use now; asking the classifier about others costs quality."""
        out = []
        for kind, source in sources.items():
            try:
                if await source.available(turn.tenant_id, turn.scope):
                    out.append(kind)
            except Exception as exc:  # noqa: BLE001  # passage search still answers
                logger.warning(
                    "agent evidence source unavailable source=%s error=%s",
                    kind.value,
                    type(exc).__name__,
                )
        return out

    async def classify(state: State) -> State:
        """One call routes the turn and, when there is history, also rewrites the message as a
        standalone query (latency: replaces the separate rewrite call)."""
        _emit(StepEvent(name="classifying"))
        turn = state["turn"]
        history = bool(turn.recent or turn.summary)
        system = prompts.CLASSIFY_SYSTEM + (prompts.ROUTE_REWRITE if history else "")
        offered = await _offered(turn)
        system += "".join(prompts.SOURCE_HINTS[k] for k in offered)
        schema: type[prompts.Classification] = prompts.Route if history else prompts.Classification
        msgs = [
            ChatMessage("system", system),
            ChatMessage(
                "user",
                f"{prompts.history_block(turn.summary, _recent(turn))}\n\n"
                f"Latest message:\n{turn.message}",
            ),
        ]
        max_tokens = (160 if history else 60) + 15 * len(offered)
        try:
            for attempt in range(2):  # one retry on invalid JSON, then default (edge cases)
                try:
                    out = await ctl.complete_json(msgs, schema, max_tokens=max_tokens)
                    query = getattr(out, "query", "").strip().strip('"') or None
                    flags = {
                        SourceKind.TABLE: out.needs_table,
                        SourceKind.GRAPH: out.needs_graph,
                    }
                    needs = [k for k in offered if flags[k]]
                    decided: dict[str, Any] = {
                        "intent": out.intent.value,
                        "complex": out.complex,
                        "route": _route(out.intent, out.complex),
                    }
                    if needs:
                        decided["needs"] = [k.value for k in needs]
                    _trace("classify", **decided)
                    return {
                        "intent": out.intent,
                        "complex": out.complex,
                        "query": query,
                        "needs": needs,
                    }
                except LLMBadOutput:
                    logger.warning("agent classify invalid output attempt=%d", attempt + 1)
            _trace(
                "classify", intent=Intent.KNOWLEDGE.value, complex=False, route="l1", default=True
            )
            return {"intent": Intent.KNOWLEDGE}
        except LLMUnavailable:
            _trace("classify", error="llm_unavailable")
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
            _llm_failed(f.answer)
            return {"outcome": Outcome.LLM_UNAVAILABLE, "answer": f.answer}
        if tail := f.finish():
            _emit(TokenEvent(text=tail))
        _trace("small_talk")
        return {"outcome": None, "answer": f.answer}

    async def decline(state: State) -> State:
        _emit(TokenEvent(text=prompts.DECLINE_TEXT))
        _trace("decline")
        return {"outcome": None, "answer": prompts.DECLINE_TEXT}

    async def rewrite(state: State) -> State:
        """No LLM call: the standalone query came with the classify call."""
        turn = state["turn"]
        query = state.get("query")
        _trace("rewrite", query=query or turn.message, rewritten=query is not None)
        return {"query": query or turn.message}

    async def lookup(state: State) -> State:
        """FR-TSQ-12, FR-GRF-09: ask the flagged sources at the same time. Passage search still
        runs after this, so a source that finds nothing or fails costs only its evidence
        (BR-TSQ-03, BR-GRF-04)."""
        turn = state["turn"]
        needs = state.get("needs", [])
        for kind in needs:
            _emit(_SOURCE_STEPS[kind])
        found = await asyncio.gather(
            *(sources[k].answer(turn.tenant_id, _question(state), turn.scope) for k in needs),
            return_exceptions=True,
        )
        evidence: list[Hit] = []
        used: list[SourceKind] = []
        failed: list[str] = []
        for kind, result in zip(needs, found, strict=True):
            if isinstance(result, Exception):
                logger.warning(
                    "agent evidence source failed source=%s error=%s",
                    kind.value,
                    type(result).__name__,
                )
                failed.append(kind.value)
            elif isinstance(result, BaseException):
                raise result
            elif result:
                used.append(kind)
                evidence += result
        _trace(
            "lookup",
            sources=[k.value for k in needs],
            used=[k.value for k in used],
            hits=_hits_view(evidence),
            degraded=failed,
            full_hits=evidence,
        )
        return {
            "evidence": evidence,
            "evidence_from": used,
            "degraded": [*state.get("degraded", []), *failed],
        }

    async def retrieve(state: State) -> State:
        _emit(StepEvent(name="searching"))
        turn, query, typed = state["turn"], _question(state), _as_typed(state)
        filters = SearchFilters(scope=turn.scope)
        try:
            result = (
                await search.search_many(turn.tenant_id, query, typed, [], filters)
                if typed
                else await search.search(turn.tenant_id, query, filters)
            )
        except SearchUnavailable:
            _trace("retrieve", error="retrieval_unavailable")
            if state.get("evidence"):
                return {"hits": [], "degraded": [*state.get("degraded", []), "retrieval"]}
            _emit(TokenEvent(text=prompts.RETRIEVAL_DOWN_TEXT))
            return {
                "outcome": Outcome.RETRIEVAL_UNAVAILABLE,
                "answer": prompts.RETRIEVAL_DOWN_TEXT,
            }
        # D-0166: no injection check here; documents are scanned at ingestion only.
        hits, left_out = _select(result.hits, min_score, min_chunks, final_k)
        _trace(
            "retrieve",
            loop=0,
            queries=[query, *typed],
            hyde_count=0,
            hits=_hits_view(hits),
            below_min_score=left_out,
            min_score=min_score,
            degraded=list(result.degraded),
            full_hits=hits,
        )
        if not hits and not state.get("evidence"):
            _emit(TokenEvent(text=prompts.NO_INFO_TEXT))
            return {
                "hits": [],
                "degraded": [*state.get("degraded", []), *result.degraded],
                "outcome": Outcome.NO_INFO,
                "answer": prompts.NO_INFO_TEXT,
            }
        return {"hits": hits, "degraded": [*state.get("degraded", []), *result.degraded]}

    async def answer(state: State) -> State:
        _emit(StepEvent(name="answering"))
        turn, hits = state["turn"], _passages(state)
        if not hits:  # weak passages only, and the retry could not be reformulated
            _emit(TokenEvent(text=prompts.NO_INFO_TEXT))
            _trace("answer", outcome=Outcome.NO_INFO.value, cited=[])
            return {"outcome": Outcome.NO_INFO, "answer": prompts.NO_INFO_TEXT}
        passages = [(i, h.citation.title, h.text) for i, h in enumerate(hits, start=1)]
        system = "\n\n".join(
            [
                prompts.ANSWER_SYSTEM,
                *(prompts.EVIDENCE_HINTS[k] for k in state.get("evidence_from", [])),
            ]
        )
        if state.get("insufficient"):  # BR-AGL-02, D-0108: allow a partial answer
            missing = "; ".join(state.get("missing") or []) or "unspecified parts"
            system = f"{system}\n\n{prompts.PARTIAL_HINT.format(missing=missing)}"
        msgs = [
            ChatMessage(
                "system",
                f"{system}\n\nContext:\n{prompts.context_block(passages)}",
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
            _llm_failed(f.answer)
            return {"outcome": Outcome.LLM_UNAVAILABLE, "answer": f.answer}
        if tail := f.finish():
            _emit(TokenEvent(text=tail))
        cited = f.cited(len(hits))
        citations = [_cite(n, hits[n - 1]) for n in cited]
        outcome = _outcome(f.outcome_label(), f.answer)
        if state.get("insufficient") and outcome == Outcome.ANSWERED:
            outcome = Outcome.PARTIAL  # BR-AGL-02: evidence judged incomplete after the retry
        _trace("answer", outcome=outcome.value, cited=cited)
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
            out = await ctl.complete_json(msgs, prompts.Plan, max_tokens=200)
        except (LLMUnavailable, LLMBadOutput):
            _trace("plan", fallback="l1")
            return {"level": "l1", "degraded": _degrade(state, "plan")}  # BR-AGL-03
        subs = [q.strip() for q in out.subquestions if q.strip()][:n] or [_question(state)]
        _trace("plan", subquestions=subs)
        return {"level": "l2", "subquestions": subs, "loops": 0}

    async def enhance(state: State) -> State:
        _emit(StepEvent(name="expanding"))
        subs = state["subquestions"]
        queries: list[str] = list(subs)
        hyde: list[str] = []
        degraded = list(state.get("degraded", []))
        lanes: list[dict[str, Any]] = [
            {"subquestion": q, "expansions": [], "hyde": None} for q in subs
        ]

        async def one(lane: dict[str, Any]) -> tuple[list[str], str]:
            """Expansions and the HyDE passage for one sub-question, in one call when both are
            on (latency, D-0110)."""
            q = lane["subquestion"]
            if l2.expansions:
                system = prompts.ENHANCE_SYSTEM if l2.hyde else prompts.EXPAND_SYSTEM
                out = await ctl.complete_json(
                    [ChatMessage("system", system.format(n=l2.expansions)), ChatMessage("user", q)],
                    prompts.Enhanced,
                    max_tokens=300 if l2.hyde else 150,
                )
                exp = [x.strip() for x in out.queries[: l2.expansions] if x.strip()]
                return exp, out.passage.strip() if l2.hyde else ""
            if l2.hyde:
                try:
                    text = await ctl.complete(
                        [ChatMessage("system", prompts.HYDE_SYSTEM), ChatMessage("user", q)],
                        max_tokens=120,
                    )
                except LLMUnavailable:
                    return [], ""
                return [], text.strip()
            return [], ""

        try:
            # Sub-questions are independent: enhance them concurrently (latency, D-0110).
            results = await asyncio.gather(*(one(lane) for lane in lanes))
        except (LLMUnavailable, LLMBadOutput):
            _trace("enhance", fallback="l1")
            return {"level": "l1", "degraded": _degrade(state, "enhance")}
        for lane, (exp, passage) in zip(lanes, results, strict=True):
            lane["expansions"] = exp
            queries += exp
            if passage:
                lane["hyde"] = passage
                hyde.append(passage)
        hyde_dropped = False
        if l2.hyde and not hyde:
            degraded.append("l2:hyde")  # BR-AGL-03: no passage only drops HyDE
            hyde_dropped = True
        _trace("enhance", lanes=lanes, hyde_dropped=hyde_dropped)
        return {"queries": queries, "hyde": hyde, "degraded": degraded}

    async def retrieve_many(state: State) -> State:
        _emit(StepEvent(name="searching"))
        loop = state.get("loops", 0)
        queries = [*state.get("queries", []), *([] if loop else _as_typed(state))]
        try:
            result = await search.search_many(
                state["turn"].tenant_id,
                _question(state),
                queries,
                state.get("hyde", []),
                SearchFilters(scope=state["turn"].scope),
            )
        except SearchUnavailable:
            _trace("retrieve_many", loop=state.get("loops", 0), error="retrieval_unavailable")
            if state.get("evidence"):
                return {
                    "hits": state.get("hits", []),
                    "degraded": [*state.get("degraded", []), "retrieval"],
                }
            _emit(TokenEvent(text=prompts.RETRIEVAL_DOWN_TEXT))
            return {
                "outcome": Outcome.RETRIEVAL_UNAVAILABLE,
                "answer": prompts.RETRIEVAL_DOWN_TEXT,
            }
        # Selected after the merge, so low scores of one round never push out good ones of another.
        merged = _merge(state.get("hits", []), result.hits)
        hits, left_out = _select(merged, min_score, min_chunks, final_k)
        degraded = [*state.get("degraded", []), *result.degraded]
        _trace(
            "retrieve_many",
            loop=state.get("loops", 0),
            queries=queries,
            hyde_count=len(state.get("hyde", [])),
            hits=_hits_view(hits),
            below_min_score=left_out,
            min_score=min_score,
            degraded=list(result.degraded),
            full_hits=hits,
        )
        if not hits and result.hits and state.get("loops", 0) < l2.max_retries:
            return {"hits": [], "degraded": degraded}  # only weak passages: let the retry run
        if not hits and not state.get("evidence"):
            _emit(TokenEvent(text=prompts.NO_INFO_TEXT))
            return {
                "hits": [],
                "degraded": degraded,
                "outcome": Outcome.NO_INFO,
                "answer": prompts.NO_INFO_TEXT,
            }
        return {"hits": hits, "degraded": degraded}

    async def evaluate(state: State) -> State:
        """D-0111: a sub-question is covered when its best rerank score over the found passages
        reaches `judge_min_score`; the uncovered ones are what the retry searches for. The LLM
        judge runs only when scores are unavailable."""
        _emit(StepEvent(name="evaluating"))
        hits = _passages(state)
        loop = state.get("loops", 0)
        parts = state.get("subquestions") or [_question(state)]
        best = await search.coverage(state["turn"].tenant_id, parts, [h.text for h in hits])
        if best is not None:
            missing = [p for p, b in zip(parts, best, strict=True) if b < l2.judge_min_score]
            _trace(
                "evaluate",
                loop=loop,
                judge="score",
                sufficient=not missing,
                missing=missing,
                scores=[round(b, 3) for b in best],
            )
            return {"insufficient": bool(missing), "missing": missing}
        passages = [(i, h.citation.title, h.text) for i, h in enumerate(hits, start=1)]
        msgs = [
            ChatMessage("system", prompts.EVALUATE_SYSTEM),
            ChatMessage(
                "user",
                f"Question:\n{_question(state)}\n\nPassages:\n{prompts.context_block(passages)}",
            ),
        ]
        try:
            out = await ctl.complete_json(msgs, prompts.Evidence, max_tokens=200)
        except (LLMUnavailable, LLMBadOutput):
            _trace("evaluate", loop=loop, error="judge_failed")
            return {"insufficient": False, "degraded": _degrade(state, "evaluate")}
        missing = [m.strip() for m in out.missing if m.strip()]
        _trace("evaluate", loop=loop, judge="llm", sufficient=out.sufficient, missing=missing)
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
            out = await ctl.complete_json(msgs, prompts.Expansions, max_tokens=150)
        except (LLMUnavailable, LLMBadOutput):
            _trace("reformulate", loop=loops, queries=[], error="reformulate_failed")
            return {"loops": loops, "degraded": _degrade(state, "reformulate"), "queries": []}
        queries = [q.strip() for q in out.queries if q.strip()][: l2.max_subquestions]
        _trace("reformulate", loop=loops, queries=queries or missing)
        return {"loops": loops, "queries": queries or missing, "hyde": []}

    def after_rewrite(state: State) -> str:
        if state.get("outcome") is None and state.get("needs"):
            return "lookup"
        return after_lookup(state)

    def after_lookup(state: State) -> str:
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
    g.add_node("classify", _spanned("classify", classify))
    g.add_node("small_talk", _spanned("small_talk", small_talk))
    g.add_node("decline", _spanned("decline", decline))
    g.add_node("rewrite", _spanned("rewrite", rewrite))
    g.add_node("retrieve", _spanned("retrieve", retrieve))
    g.add_node("answer", _spanned("answer", answer))
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", after_classify, ["small_talk", "decline", "rewrite", END])
    g.add_edge("small_talk", END)
    g.add_edge("decline", END)
    g.add_node("plan", _spanned("plan", plan))
    g.add_node("enhance", _spanned("enhance", enhance))
    g.add_node("retrieve_many", _spanned("retrieve_many", retrieve_many))
    g.add_node("evaluate", _spanned("evaluate", evaluate))
    g.add_node("reformulate", _spanned("reformulate", reformulate))
    g.add_node("lookup", _spanned("lookup", lookup))
    g.add_conditional_edges("rewrite", after_rewrite, ["lookup", "plan", "retrieve", END])
    g.add_conditional_edges("lookup", after_lookup, ["plan", "retrieve", END])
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
        department_id=c.department_id,
        title=c.title,
        filename=c.filename,
        version=c.version,
        section=c.section,
        page_start=c.page_start,
        page_end=c.page_end,
        score=rerank if rerank is not None else hit.scores.rrf,
        text=hit.text,
    )


def _merge(old: list[Hit], new: list[Hit]) -> list[Hit]:
    """FR-AGL-06: union of earlier and new hits, deduplicated; interleaved so a retry's hits for
    the missing parts are not all cut by the cap."""
    seen: set[tuple[Any, int, str]] = set()
    out: list[Hit] = []
    for pair in zip(old, new, strict=False):
        for h in pair:
            _add(h, seen, out)
    for h in [*old[len(new) :], *new[len(old) :]]:
        _add(h, seen, out)
    return out


def _add(h: Hit, seen: set[tuple[Any, int, str]], out: list[Hit]) -> None:
    key = (h.citation.document_id, h.citation.version, h.text)
    if key not in seen:
        seen.add(key)
        out.append(h)
