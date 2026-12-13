"""BR-AGT-06: with an external LLM provider every message is PII-redacted before it leaves the
process; redaction failure fails closed as `LLMUnavailable`."""

from collections.abc import AsyncIterator, Sequence

from pydantic import BaseModel

from app.core.ai.llm import LLM, ChatMessage, LLMUnavailable
from app.core.guardrails.pii import TextRedactor


class RedactingLLM:
    def __init__(self, inner: LLM, redactor: TextRedactor) -> None:
        self._inner = inner
        self._redactor = redactor

    @property
    def model(self) -> str:
        return self._inner.model

    async def _redact(self, messages: Sequence[ChatMessage]) -> list[ChatMessage]:
        try:
            out = await self._redactor.redact_texts([m.content for m in messages])
        except Exception:  # noqa: BLE001  # fail closed, never forward unredacted text
            raise LLMUnavailable from None
        return [ChatMessage(m.role, t) for m, t in zip(messages, out.texts, strict=True)]

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        return await self._inner.complete(await self._redact(messages), max_tokens)

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M:
        return await self._inner.complete_json(await self._redact(messages), schema, max_tokens)

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        redacted = await self._redact(messages)
        async for piece in self._inner.stream(redacted, max_tokens):
            yield piece
