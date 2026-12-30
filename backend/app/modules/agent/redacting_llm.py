"""BR-AGT-06, FR-PII-29: with an external LLM provider personal data that nobody approved is
replaced by temporary identifiers before a message leaves the process, and put back in what
returns. A failure fails closed as `LLMUnavailable`."""

from collections.abc import AsyncIterator, Sequence
from typing import Any

from pydantic import BaseModel

from app.core.ai.llm import LLM, ChatMessage, LLMUnavailable
from app.core.guardrails.identifiers import Identifiers, split_open
from app.core.guardrails.kept import KeptValues, current, identify_others
from app.core.guardrails.pii import TextRedactor


class RedactingLLM:
    def __init__(self, inner: LLM, redactor: TextRedactor) -> None:
        self._inner = inner
        self._redactor = redactor

    @property
    def model(self) -> str:
        return self._inner.model

    async def _redact(
        self, messages: Sequence[ChatMessage]
    ) -> tuple[list[ChatMessage], Identifiers]:
        kept = current() or KeptValues()
        try:
            texts = await identify_others(self._redactor, [m.content for m in messages], kept)
        except Exception:  # noqa: BLE001  # fail closed, never forward unredacted text
            raise LLMUnavailable from None
        out = [ChatMessage(m.role, t) for m, t in zip(messages, texts, strict=True)]
        return out, kept.identifiers

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        redacted, identifiers = await self._redact(messages)
        return identifiers.restore(await self._inner.complete(redacted, max_tokens))

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M:
        redacted, identifiers = await self._redact(messages)
        out = await self._inner.complete_json(redacted, schema, max_tokens)
        data = out.model_dump(by_alias=True)
        restored = _restore(data, identifiers)
        if restored == data:
            return out
        try:
            return schema.model_validate(restored)
        except ValueError:  # a value longer than the schema allows, for example
            raise LLMUnavailable from None

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        redacted, identifiers = await self._redact(messages)
        waiting = ""
        async for piece in self._inner.stream(redacted, max_tokens):
            ready, waiting = split_open(waiting + piece)
            if ready:
                yield identifiers.restore(ready)
        if waiting:
            yield identifiers.restore_end(waiting)


def _restore(value: Any, identifiers: Identifiers) -> Any:
    if isinstance(value, str):
        return identifiers.restore(value)
    if isinstance(value, list):
        return [_restore(v, identifiers) for v in value]
    if isinstance(value, dict):
        return {_restore(k, identifiers): _restore(v, identifiers) for k, v in value.items()}
    return value
