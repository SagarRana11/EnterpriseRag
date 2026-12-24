"""Conversation memory (FR-AGT-09): last N turns verbatim + a rolling summary of older turns.

A turn is one user message and its reply, so the window holds up to 2 x N messages. Older
messages not yet folded into the summary are summarised once their size passes
`memory_summary_tokens` (estimated as chars / 4); until then they are simply dropped from the
prompt. Summary failure keeps the old summary (memory degrades, the turn still runs).
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.core import tracing
from app.core.ai.llm import LLM, ChatMessage, LLMUnavailable
from app.modules.conversation.schemas import Memory, Role, Turn

SUMMARY_PROMPT = (
    "You maintain a running summary of a conversation between a user and a document assistant. "
    "Update the summary with the new messages. Keep names, numbers, documents and open "
    "questions the user may refer back to. At most 200 words. Reply with the summary only."
)


@dataclass(frozen=True)
class MemoryMessage:
    seq: int
    role: Role
    content: str


@dataclass(frozen=True)
class SummaryUpdate:
    summary: str
    summarized_until: int


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def build_memory(
    messages: Sequence[MemoryMessage], summary: str | None, recent_turns: int
) -> Memory:
    recent = list(messages)[-2 * recent_turns :] if recent_turns else []
    return Memory(summary=summary, recent=[Turn(role=m.role, content=m.content) for m in recent])


async def refresh_summary(
    llm: LLM,
    messages: Sequence[MemoryMessage],
    summary: str | None,
    summarized_until: int,
    recent_turns: int,
    threshold_tokens: int,
) -> SummaryUpdate | None:
    """New summary when older unsummarised history passes the threshold, else None."""
    older = list(messages)[: max(len(messages) - 2 * recent_turns, 0)]
    pending = [m for m in older if m.seq > summarized_until]
    if not pending or sum(estimate_tokens(m.content) for m in pending) <= threshold_tokens:
        return None
    transcript = "\n".join(f"{m.role.value}: {m.content}" for m in pending)
    prompt = [
        ChatMessage("system", SUMMARY_PROMPT),
        ChatMessage(
            "user", f"Current summary:\n{summary or '(none)'}\n\nNew messages:\n{transcript}"
        ),
    ]
    try:
        with tracing.step(
            "memory.summary", input={"summary": summary, "new_messages": transcript}
        ) as span:
            text = (await llm.complete(prompt, max_tokens=400)).strip()
            span.update(output=text)
    except LLMUnavailable:
        return None
    if not text:
        return None
    return SummaryUpdate(summary=text, summarized_until=pending[-1].seq)
