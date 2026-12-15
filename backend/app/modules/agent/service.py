"""Public service interface of the agent module (FR-AGT-11): `AgentService.run_turn`."""

from collections.abc import AsyncIterator
from typing import Any

from app.core import tracing
from app.core.ai.llm import LLM
from app.modules.agent import telemetry
from app.modules.agent.graph import Search, build_graph
from app.modules.agent.prompts import LLM_DOWN_TEXT
from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    Intent,
    L2Params,
    Outcome,
    StepEvent,
    TokenEvent,
    TraceEvent,
    TurnInput,
)


class AgentService:
    def __init__(
        self,
        llm: LLM,
        search: Search,
        answer_max_tokens: int | None = None,
        l2: L2Params | None = None,
        final_k: int = 8,
        fast_llm: LLM | None = None,
    ) -> None:
        self._graph = build_graph(llm, search, answer_max_tokens, l2, final_k, fast_llm)

    async def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]:
        clock = telemetry.TurnClock()
        final: dict[str, Any] = {}
        with (
            telemetry.turn_span() as span,
            tracing.step("agent.turn", session_id=turn.session_id) as trace_step,
        ):
            trace_step.update(input={"message": turn.message, "summary": turn.summary})
            async for mode, data in self._graph.astream(
                {"turn": turn}, stream_mode=["custom", "values"]
            ):
                if mode == "custom" and isinstance(data, StepEvent | TokenEvent | TraceEvent):
                    if isinstance(data, TokenEvent):
                        clock.token()
                    yield data
                elif mode == "values":
                    final = data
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
