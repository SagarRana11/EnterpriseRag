"""Public service interface of the guardrails module (FR-GRD-01). The agent calls only this.

Fail policy (BR-GRD-01): an error or timeout in the injection or PII rails blocks (fail closed);
in the toxicity rail it passes and records verdict `error` (fail open)."""

import asyncio
import base64
import hashlib
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.guardrails.injection import InjectionClassifier
from app.core.guardrails.pii import TextRedactor
from app.core.guardrails.toxicity import ToxicityChecker
from app.core.logging import security_logger
from app.modules.guardrails.models import SecurityEvent
from app.modules.guardrails.repository import SqlSecurityEventRepository
from app.modules.guardrails.schemas import (
    ChunkIn,
    EventFilter,
    OutputDecision,
    Rail,
    RailDecision,
    SecurityEventOut,
    SecurityEventPage,
    TurnContext,
    Verdict,
)

log = logging.getLogger(__name__)
T = TypeVar("T")

EXCERPT_CHARS = 200
# FR-GRD-03: the conversational rail joins the last 3 user turns (D-0113).
CONVERSATION_WINDOW = 3
# FR-GRD-07: an answer repeating any run of this many system-prompt words is a leak.
LEAK_SHINGLE_WORDS = 8
_WORD = re.compile(r"\w+")


class InvalidCursor(ValueError):
    pass


def encode_cursor(created_at: datetime, event_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{event_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        stamp, event_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        return datetime.fromisoformat(stamp), uuid.UUID(event_id)
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursor("invalid cursor") from exc


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = [w.lower() for w in _WORD.findall(text)]
    n = LEAK_SHINGLE_WORDS
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


class GuardrailsService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        injection: InjectionClassifier,
        toxicity: ToxicityChecker,
        redactor: TextRedactor,
        timeout_s: float,
        system_prompts: Sequence[str] = (),
        allowed_replies: Sequence[str] = (),
    ) -> None:
        self._sessions = sessions
        self._injection = injection
        self._toxicity = toxicity
        self._redactor = redactor
        self._timeout = timeout_s
        self._leak_shingles: set[tuple[str, ...]] = set()
        for prompt in system_prompts:
            self._leak_shingles |= _shingles(prompt)
        # Prompts quote fixed replies the model must send verbatim (e.g. the no-info text).
        for reply in allowed_replies:
            self._leak_shingles -= _shingles(reply)

    async def _run(self, call: Callable[[], Awaitable[T]]) -> T:
        return await asyncio.wait_for(call(), timeout=self._timeout)

    # --- Input (FR-GRD-02, FR-GRD-03) ---------------------------------------------------------
    async def check_input(
        self, ctx: TurnContext, text: str, previous_user_turns: Sequence[str] = ()
    ) -> RailDecision:
        window = [*previous_user_turns[-(CONVERSATION_WINDOW - 1) :], text]
        texts = [text, "\n".join(window)] if len(window) > 1 else [text]
        try:
            verdicts = await self._run(lambda: self._injection.classify(texts, chat=True))
        except Exception:  # BR-GRD-01: fail closed
            log.exception("injection rail failed")
            await self._record(ctx, Rail.INPUT_INJECTION, Verdict.BLOCK, "rail error", text)
            return RailDecision(allowed=False, rail=Rail.INPUT_INJECTION)
        for rail, verdict in zip(
            (Rail.INPUT_INJECTION, Rail.CONVERSATION_INJECTION), verdicts, strict=False
        ):
            if verdict.hit:
                reason = f"{verdict.rule} score={verdict.score:.2f}"
                await self._record(ctx, rail, Verdict.BLOCK, reason, text)
                return RailDecision(allowed=False, rail=rail)
        return RailDecision(allowed=True)

    # --- Retrieval (FR-GRD-05, BR-GRD-03) -----------------------------------------------------
    async def check_chunks(self, ctx: TurnContext, chunks: Sequence[ChunkIn]) -> list[int]:
        """Indices of the chunks that may enter the prompt."""
        if not chunks:
            return []
        try:
            verdicts = await self._run(lambda: self._injection.classify([c.text for c in chunks]))
        except Exception:  # BR-GRD-01: fail closed, no chunk enters the prompt
            log.exception("retrieval injection rail failed")
            await self._record(ctx, Rail.RETRIEVAL_INJECTION, Verdict.DROP, "rail error", None)
            return []
        kept: list[int] = []
        dropped: list[SecurityEvent] = []
        for i, (chunk, verdict) in enumerate(zip(chunks, verdicts, strict=True)):
            if not verdict.hit:
                kept.append(i)
                continue
            refs = {
                "document_id": str(chunk.document_id) if chunk.document_id else None,
                "version_id": str(chunk.version_id) if chunk.version_id else None,
                "chunk_id": chunk.chunk_id,
            }
            reason = f"{verdict.rule} score={verdict.score:.2f}"
            dropped.append(
                await self._event(ctx, Rail.RETRIEVAL_INJECTION, Verdict.DROP, reason, None, refs)
            )
        await self._save(dropped)
        return kept

    # --- Output (FR-GRD-06, FR-GRD-07) --------------------------------------------------------
    async def check_output(self, ctx: TurnContext, text: str) -> OutputDecision:
        """One sentence while streaming, or the whole answer at the end."""
        if self._leak_shingles & _shingles(text):
            await self._record(ctx, Rail.OUTPUT_PROMPT_LEAK, Verdict.BLOCK, "prompt echo", text)
            return OutputDecision(allowed=False, text="", rail=Rail.OUTPUT_PROMPT_LEAK)
        try:
            masked = (await self._run(lambda: self._redactor.redact_texts([text]))).texts[0]
        except Exception:  # BR-GRD-01: fail closed
            log.exception("output PII rail failed")
            await self._record(ctx, Rail.OUTPUT_PII, Verdict.BLOCK, "rail error", None)
            return OutputDecision(allowed=False, text="", rail=Rail.OUTPUT_PII)
        try:
            (tox,) = await self._run(lambda: self._toxicity.check([masked]))
        except Exception:  # BR-GRD-01: fail open
            log.exception("toxicity rail failed")
            await self._record(ctx, Rail.OUTPUT_TOXICITY, Verdict.ERROR, "rail error", None)
            return OutputDecision(allowed=True, text=masked)
        if tox.hit:
            reason = f"{tox.label} score={tox.score:.2f}"
            await self._record(ctx, Rail.OUTPUT_TOXICITY, Verdict.BLOCK, reason, masked)
            return OutputDecision(allowed=False, text="", rail=Rail.OUTPUT_TOXICITY)
        return OutputDecision(allowed=True, text=masked)

    # --- Events (FR-GRD-09, FR-GRD-10) --------------------------------------------------------
    async def list_events(
        self,
        tenant_id: uuid.UUID,
        filters: EventFilter,
        cursor: str | None,
        limit: int,
    ) -> SecurityEventPage:
        after = decode_cursor(cursor) if cursor else None
        async with self._sessions() as session:
            rows = await SqlSecurityEventRepository(session).list(
                tenant_id, filters, after, limit + 1
            )
        page = rows[:limit]
        nxt = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
        return SecurityEventPage(
            items=[SecurityEventOut.model_validate(r, from_attributes=True) for r in page],
            next_cursor=nxt,
        )

    async def _event(
        self,
        ctx: TurnContext,
        rail: Rail,
        verdict: Verdict,
        reason: str,
        text: str | None,
        refs: dict[str, Any] | None = None,
    ) -> SecurityEvent:
        digest = hashlib.sha256(text.encode()).hexdigest() if text is not None else None
        excerpt = None
        if text is not None:
            try:  # BR-GRD-02: only a redacted excerpt is kept
                excerpt = (await self._redactor.redact_texts([text[:EXCERPT_CHARS]])).texts[0]
            except Exception:
                log.warning("excerpt redaction failed; event stored without excerpt")
        return SecurityEvent(
            id=uuid.uuid4(),
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            conversation_id=ctx.conversation_id,
            rail=rail.value,
            verdict=verdict.value,
            reason=reason,
            refs=refs or {},
            message_hash=digest,
            excerpt=excerpt,
        )

    async def _record(
        self, ctx: TurnContext, rail: Rail, verdict: Verdict, reason: str, text: str | None
    ) -> None:
        await self._save([await self._event(ctx, rail, verdict, reason, text)])

    async def _save(self, events: list[SecurityEvent]) -> None:
        if not events:
            return
        for e in events:
            security_logger().warning(
                "guardrail %s %s tenant=%s user=%s", e.rail, e.verdict, e.tenant_id, e.user_id
            )
        try:
            async with self._sessions() as session:
                await SqlSecurityEventRepository(session).add(events)
        except Exception:  # Error handling: the turn result does not depend on the write
            log.exception("security event write failed")
