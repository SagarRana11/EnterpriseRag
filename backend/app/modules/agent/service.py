"""Public service interface of the agent module (FR-AGT-11): `AgentService.run_turn`."""

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import aclosing
from typing import Any

from app.core import tracing
from app.core.ai.llm import LLM
from app.core.guardrails.kept import KeptValues, Reviewed, use
from app.modules.agent import telemetry
from app.modules.agent.approved import ApprovingSearch, ApprovingSource
from app.modules.agent.graph import EvidenceSource, Guard, Search, build_graph, turn_context
from app.modules.agent.prompts import LLM_DOWN_TEXT
from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    Intent,
    L2Params,
    Outcome,
    SourceKind,
    StepEvent,
    TokenEvent,
    TraceEvent,
    TurnInput,
)
from app.modules.agent.stream_filter import SentenceBuffer
from app.modules.guardrails.schemas import REFUSAL_MESSAGE, RailDecision

log = logging.getLogger(__name__)


class AgentService:
    def __init__(
        self,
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
        reviewed: Reviewed | None = None,
    ) -> None:
        self._guard = guard
        if reviewed is not None:
            search = ApprovingSearch(search, reviewed)
            sources = {k: ApprovingSource(s, reviewed) for k, s in (sources or {}).items()}
        self._graph = build_graph(
            llm,
            search,
            answer_max_tokens,
            l2,
            final_k,
            fast_llm,
            guard,
            min_score,
            sources,
            min_chunks,
        )

    @staticmethod
    async def _input_gate(guard: Guard, turn: TurnInput) -> RailDecision:
        """FR-GRD-02, FR-GRD-03: the message and the last 3 user turns joined."""
        previous = [t.content for t in turn.recent if t.role == "user"]
        try:
            return await guard.check_input(turn_context(turn), turn.message, previous)
        except Exception:  # BR-GRD-01: the input rail fails closed
            log.exception("input rail failed")
            return RailDecision(allowed=False)

    async def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]:
        kept = KeptValues()
        async with aclosing(self._run_turn(turn)) as events:
            while True:
                # Set per step: the caller may take each event in a task of its own.
                with use(kept):
                    try:
                        event = await anext(events)
                    except StopAsyncIteration:
                        return
                yield event

    async def _run_turn(self, turn: TurnInput) -> AsyncGenerator[AgentEvent]:
        clock = telemetry.TurnClock()
        final: dict[str, Any] = {}
        with (
            telemetry.turn_span() as span,
            tracing.step("agent.turn", session_id=turn.session_id) as trace_step,
        ):
            trace_step.update(input={"message": turn.message, "summary": turn.summary})
            guard, ctx = self._guard, turn_context(turn)
            # NFR-GRD-01: the input rail runs beside classify+rewrite; events wait for it.
            gate = asyncio.create_task(self._input_gate(guard, turn)) if guard else None
            held: list[AgentEvent] = []
            sentences = SentenceBuffer()
            shown: list[str] = []
            blocked = False
            sent = False  # a token reached the client

            async def release(text: str) -> bool:
                """Output rail on finished sentences (FR-GRD-06, FR-GRD-07); False = blocked."""
                if not text or guard is None:
                    return True
                decision = await guard.check_output(ctx, text)
                if not decision.allowed:
                    return False
                shown.append(decision.text)
                held.append(TokenEvent(text=decision.text))
                return True

            try:
                async with aclosing(
                    self._graph.astream({"turn": turn}, stream_mode=["custom", "values"])
                ) as stream:
                    async for mode, data in stream:
                        if mode == "values":
                            final = data
                            continue
                        if isinstance(data, TokenEvent):
                            if guard is None:
                                held.append(data)
                            elif not await release(sentences.feed(data.text)):
                                blocked = True
                                break
                        elif isinstance(data, StepEvent | TraceEvent):
                            held.append(data)
                        if gate is not None and gate.done() and not gate.result().allowed:
                            blocked = True
                            break
                        if gate is None or gate.done():
                            for event in held:
                                if isinstance(event, TokenEvent):
                                    clock.token()  # when the reader sees it, not the graph
                                    sent = True
                                yield event
                            held.clear()
                if not blocked and not await release(sentences.flush()):
                    blocked = True
                if guard is not None and not blocked and len(shown) > 1:
                    # FR-GRD-07: a leak or toxicity can span sentences; check the whole answer.
                    whole = await guard.check_output(ctx, "".join(shown))
                    blocked = not whole.allowed
                    if whole.allowed:  # stored answer: masked as a whole (split identifiers)
                        shown = [whole.text]
                if gate is not None and not (await gate).allowed:
                    blocked = True
            finally:
                if gate is not None and not gate.done():
                    gate.cancel()
            input_blocked = (
                gate is not None
                and gate.done()
                and not gate.cancelled()
                and not gate.result().allowed
            )
            if not blocked:
                for event in held:
                    if isinstance(event, TokenEvent):
                        clock.token()
                    yield event
            else:
                # FR-GRD-08: fixed refusal; sentences already shown passed every rail.
                clock.token()
                yield TokenEvent(text=("\n\n" if sent else "") + REFUSAL_MESSAGE)
                final = {**final, "outcome": Outcome.BLOCKED, "answer": REFUSAL_MESSAGE}
                final["citations"] = []
                final["blocked_by"] = "input" if input_blocked else "output"
            if guard is not None and not blocked and shown:
                final = {**final, "answer": "".join(shown).strip()}
            intent: Intent = final.get("intent", Intent.KNOWLEDGE)
            outcome: Outcome | None = final.get("outcome")
            done = DoneEvent(
                intent=intent,
                outcome=outcome,
                answer=final.get("answer", ""),
                standalone_query=final.get("query"),
                citations=final.get("citations", []),
                degraded=final.get("degraded", []),
                level="l2" if final.get("level") == "l2" else "l1",
                loops=final.get("loops", 0),
                blocked_by=final.get("blocked_by"),
            )
            total = clock.finish(
                intent.value, outcome.value if outcome else None, done.level, done.loops
            )
            # Enums and counts only on the OTel span (no user text).
            span.set_attribute("agent.intent", intent.value)
            span.set_attribute("agent.outcome", outcome.value if outcome else "none")
            span.set_attribute("agent.citations", len(done.citations))
            span.set_attribute("agent.level", done.level)
            span.set_attribute("agent.duration_s", total)
            # D-0101: citations go to Langfuse for development observability (content flag).
            trace_step.record(
                output=lambda: {
                    "answer": done.answer,
                    "standalone_query": done.standalone_query,
                    "citations": [
                        c.model_dump(mode="json", exclude={"text"}) for c in done.citations
                    ],
                },
                metadata=lambda: {
                    "intent": intent.value,
                    "outcome": outcome.value if outcome else None,
                    "degraded": done.degraded,
                    "level": done.level,
                    "loops": done.loops,
                    "first_token_s": clock.first_token,
                    "total_s": total,
                },
            )
        if outcome == Outcome.LLM_UNAVAILABLE:
            yield ErrorEvent(message=LLM_DOWN_TEXT)
        yield done
