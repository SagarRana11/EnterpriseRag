"""Chat LLM port and OpenAI-compatible adapter (FR-AGT-01, NFR-AGT-03, C-ARCH-3).

One adapter serves both providers: Ollama exposes the OpenAI chat API (`LLM_PROVIDER=local`,
default `qwen2.5:7b-instruct`, D-0102) and OpenAI is the same API with a key. Transport and
provider errors raise `LLMUnavailable` with a safe message, because provider errors may echo
the prompt. Output that does not match the requested schema raises `LLMBadOutput`.
"""

import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from openai import AsyncOpenAI, OpenAIError
from pydantic import BaseModel, ValidationError

from app.core.config import Settings

SAFE_LLM_ERROR = "language model unavailable"
SAFE_LLM_OUTPUT_ERROR = "language model returned invalid structured output"

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str


class LLMUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__(SAFE_LLM_ERROR)


class LLMBadOutput(ValueError):
    def __init__(self) -> None:
        super().__init__(SAFE_LLM_OUTPUT_ERROR)


class LLM(Protocol):
    @property
    def model(self) -> str: ...

    async def complete(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> str: ...

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M: ...

    def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]: ...


def json_instruction(schema: type[BaseModel]) -> str:
    """System text asking for one JSON object matching `schema` (small local models need it
    spelled out; `response_format=json_object` alone only guarantees valid JSON)."""
    return "Reply with one JSON object only, no prose, matching this JSON Schema:\n" + json.dumps(
        schema.model_json_schema(), separators=(",", ":")
    )


def parse_json[M: BaseModel](text: str, schema: type[M]) -> M:
    try:
        return schema.model_validate_json(text.strip())
    except ValidationError:
        raise LLMBadOutput from None


class OpenAICompatLLM:
    def __init__(self, settings: Settings, http_client: Any = None) -> None:
        if settings.llm_provider == "openai":
            key = settings.openai_api_key
            api_key = key.get_secret_value() if key else ""
            base_url: str | None = None
            self._model = settings.llm_openai_model
        else:
            api_key = "ollama"  # Ollama ignores the key, the SDK requires one.
            base_url = settings.llm_base_url
            self._model = settings.llm_model
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=0,
            timeout=settings.llm_timeout_s,
            http_client=http_client,
        )
        self._max_tokens = settings.llm_max_tokens

    @property
    def model(self) -> str:
        return self._model

    async def aclose(self) -> None:
        await self._client.close()

    @staticmethod
    def _payload(messages: Sequence[ChatMessage]) -> list[Any]:
        return [{"role": m.role, "content": m.content} for m in messages]

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=self._payload(messages),
                max_tokens=max_tokens or self._max_tokens,
                temperature=0,
            )
            return resp.choices[0].message.content or ""
        except (OpenAIError, IndexError, AttributeError):
            raise LLMUnavailable from None

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M:
        msgs = [ChatMessage("system", json_instruction(schema)), *messages]
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=self._payload(msgs),
                max_tokens=max_tokens or self._max_tokens,
                temperature=0,
                response_format={"type": "json_object"},
            )
            text = resp.choices[0].message.content or ""
        except (OpenAIError, IndexError, AttributeError):
            raise LLMUnavailable from None
        return parse_json(text, schema)

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        try:
            chunks = await self._client.chat.completions.create(
                model=self._model,
                messages=self._payload(messages),
                max_tokens=max_tokens or self._max_tokens,
                temperature=0,
                stream=True,
            )
            async for chunk in chunks:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except OpenAIError:
            raise LLMUnavailable from None


def build_llm(settings: Settings) -> OpenAICompatLLM:
    return OpenAICompatLLM(settings)
