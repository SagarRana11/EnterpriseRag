"""Chat LLM port and adapters (FR-AGT-01, NFR-AGT-03, C-ARCH-3).

`LLM_PROVIDER=local` talks to Ollama's native `/api/chat` (default `qwen2.5:7b-instruct`,
D-0102, D-0108); `openai` uses the OpenAI chat API with a key; `anthropic` uses the Anthropic
Messages API with a key (D-0168). Transport and provider errors
raise `LLMUnavailable` with a safe message, because provider errors may echo the prompt.
Output that does not match the requested schema raises `LLMBadOutput`.
"""

import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx
from openai import AsyncOpenAI, OpenAIError
from pydantic import BaseModel, ValidationError

from app.core import tracing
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


class _TracedLLM:
    _model: str
    _max_tokens: int
    _sampling: dict[str, Any] = {"temperature": 0}  # noqa: RUF012

    @property
    def model(self) -> str:
        return self._model

    @staticmethod
    def _payload(messages: Sequence[ChatMessage]) -> list[Any]:
        return [{"role": m.role, "content": m.content} for m in messages]

    def _generation(
        self, name: str, messages: Sequence[ChatMessage], max_tokens: int | None, **params: Any
    ) -> Any:
        """A Langfuse generation (FR-TRC-02): prompt, output, model, tokens; content-gated."""
        return tracing.step(
            name,
            as_type="generation",
            model=self._model,
            input=self._payload(messages),
            model_parameters={
                "max_tokens": max_tokens or self._max_tokens,
                **self._sampling,
                **params,
            },
        )

    @staticmethod
    def _usage(step: tracing.Step, resp: Any) -> None:
        usage = getattr(resp, "usage", None)
        if usage is not None:
            step.update(
                usage_details={
                    "input": usage.prompt_tokens or 0,
                    "output": usage.completion_tokens or 0,
                }
            )


class OpenAICompatLLM(_TracedLLM):
    """OpenAI chat API (`LLM_PROVIDER=openai`)."""

    def __init__(
        self, settings: Settings, http_client: Any = None, model: str | None = None
    ) -> None:
        key = settings.openai_api_key
        self._model = model or settings.llm_openai_model
        self._client = AsyncOpenAI(
            api_key=key.get_secret_value() if key else "",
            max_retries=0,
            timeout=settings.llm_timeout_s,
            http_client=http_client,
        )
        self._max_tokens = settings.llm_max_tokens

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        with self._generation("llm.complete", messages, max_tokens) as gen:
            try:
                resp = await self._client.chat.completions.create(
                    model=self._model,
                    messages=self._payload(messages),
                    max_tokens=max_tokens or self._max_tokens,
                    temperature=0,
                )
                text = resp.choices[0].message.content or ""
            except (OpenAIError, IndexError, AttributeError) as exc:
                gen.update(level="ERROR", status_message=type(exc).__name__)
                raise LLMUnavailable from None
            gen.update(output=text)
            self._usage(gen, resp)
            return text

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M:
        msgs = [ChatMessage("system", json_instruction(schema)), *messages]
        with self._generation(
            f"llm.json.{schema.__name__}", msgs, max_tokens, response_format="json_object"
        ) as gen:
            try:
                resp = await self._client.chat.completions.create(
                    model=self._model,
                    messages=self._payload(msgs),
                    max_tokens=max_tokens or self._max_tokens,
                    temperature=0,
                    response_format={"type": "json_object"},
                )
                text = resp.choices[0].message.content or ""
            except (OpenAIError, IndexError, AttributeError) as exc:
                gen.update(level="ERROR", status_message=type(exc).__name__)
                raise LLMUnavailable from None
            gen.update(output=text)
            self._usage(gen, resp)
            try:
                return parse_json(text, schema)
            except LLMBadOutput:
                gen.update(level="WARNING", status_message="output does not match schema")
                raise

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        with self._generation("llm.stream", messages, max_tokens, stream=True) as gen:
            parts: list[str] = []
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
                        parts.append(chunk.choices[0].delta.content)
                        yield chunk.choices[0].delta.content
            except OpenAIError as exc:
                gen.update(level="ERROR", status_message=type(exc).__name__)
                raise LLMUnavailable from None
            else:
                gen.update(output="".join(parts))  # also when the reply is empty
            finally:
                if parts:  # nothing streamed: the step records why instead (FR-TRC-09)
                    gen.update(output="".join(parts))


class OllamaLLM(_TracedLLM):
    """Ollama native chat API (`LLM_PROVIDER=local`, D-0108): `/api/chat` with `format` set to
    the JSON Schema for structured output and NDJSON streaming."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        model: str | None = None,
        num_ctx: int | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self._model = model or settings.llm_model
        self._max_tokens = settings.llm_max_tokens
        self._num_ctx = num_ctx
        base = settings.llm_base_url.rstrip("/").removesuffix("/v1")  # old OpenAI-compat URL
        self._url = f"{base}/api/chat"
        self._client = http_client or httpx.AsyncClient(timeout=timeout_s or settings.llm_timeout_s)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _body(
        self, messages: Sequence[ChatMessage], max_tokens: int | None, **extra: Any
    ) -> dict[str, Any]:
        options: dict[str, Any] = {"temperature": 0, "num_predict": max_tokens or self._max_tokens}
        if self._num_ctx:
            options["num_ctx"] = self._num_ctx  # Ollama's default window cuts long prompts
        return {
            "model": self._model,
            "messages": self._payload(messages),
            "options": options,
            **extra,
        }

    @staticmethod
    def _usage_native(step: tracing.Step, data: dict[str, Any]) -> None:
        if "prompt_eval_count" in data or "eval_count" in data:
            step.update(
                usage_details={
                    "input": int(data.get("prompt_eval_count") or 0),
                    "output": int(data.get("eval_count") or 0),
                }
            )

    async def _chat(self, gen: tracing.Step, body: dict[str, Any]) -> str:
        try:
            resp = await self._client.post(self._url, json={**body, "stream": False})
            resp.raise_for_status()
            data = resp.json()
            text = str(data["message"]["content"] or "")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            gen.update(level="ERROR", status_message=type(exc).__name__)
            raise LLMUnavailable from None
        gen.update(output=text)
        self._usage_native(gen, data)
        return text

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        with self._generation("llm.complete", messages, max_tokens) as gen:
            return await self._chat(gen, self._body(messages, max_tokens))

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M:
        msgs = [ChatMessage("system", json_instruction(schema)), *messages]
        fmt = schema.model_json_schema()
        with self._generation(
            f"llm.json.{schema.__name__}", msgs, max_tokens, format="schema"
        ) as gen:
            text = await self._chat(gen, self._body(msgs, max_tokens, format=fmt))
            try:
                return parse_json(text, schema)
            except LLMBadOutput:
                gen.update(level="WARNING", status_message="output does not match schema")
                raise

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        with self._generation("llm.stream", messages, max_tokens, stream=True) as gen:
            parts: list[str] = []
            body = {**self._body(messages, max_tokens), "stream": True}
            try:
                async with self._client.stream("POST", self._url, json=body) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        data = json.loads(line)
                        if "error" in data:
                            raise ValueError("ollama stream error")
                        piece = (data.get("message") or {}).get("content") or ""
                        if piece:
                            parts.append(piece)
                            yield piece
                        if data.get("done"):
                            self._usage_native(gen, data)
            except (httpx.HTTPError, ValueError) as exc:
                gen.update(level="ERROR", status_message=type(exc).__name__)
                raise LLMUnavailable from None
            else:
                gen.update(output="".join(parts))  # also when the reply is empty
            finally:
                if parts:  # nothing streamed: the step records why instead (FR-TRC-09)
                    gen.update(output="".join(parts))


class AnthropicLLM(_TracedLLM):
    """Anthropic Messages API (`LLM_PROVIDER=anthropic`, D-0168) over httpx: system messages go
    to the top-level `system` field; streaming reads `content_block_delta` SSE events.

    Current Claude models reject `temperature` and always think; thinking counts towards
    `max_tokens`, so THINKING_TOKENS is added to the caller's answer cap."""

    VERSION = "2023-06-01"
    THINKING_TOKENS = 4096

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        model: str | None = None,
    ) -> None:
        key = settings.anthropic_api_key
        self._model = model or settings.llm_anthropic_model
        self._max_tokens = settings.llm_max_tokens
        self._effort = settings.llm_anthropic_effort
        self._sampling = {"effort": self._effort} if self._effort else {}
        self._url = settings.anthropic_base_url.rstrip("/") + "/v1/messages"
        self._headers = {
            "x-api-key": key.get_secret_value() if key else "",
            "anthropic-version": self.VERSION,
            "content-type": "application/json",
        }
        self._client = http_client or httpx.AsyncClient(timeout=settings.llm_timeout_s)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _body(self, messages: Sequence[ChatMessage], max_tokens: int | None) -> dict[str, Any]:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        turns = [{"role": m.role, "content": m.content} for m in messages if m.role != "system"]
        while turns and turns[0]["role"] != "user":  # the API needs a user turn first
            turns.pop(0)
        if not turns:
            system, turns = "", [{"role": "user", "content": system}]
        body: dict[str, Any] = {
            "model": self._model,
            "messages": turns,
            "max_tokens": (max_tokens or self._max_tokens) + self.THINKING_TOKENS,
        }
        if self._effort:
            body["output_config"] = {"effort": self._effort}
        if system:
            body["system"] = system
        return body

    @staticmethod
    def _usage_anthropic(step: tracing.Step, usage: dict[str, Any] | None) -> None:
        if usage:
            step.update(
                usage_details={
                    "input": int(usage.get("input_tokens") or 0),
                    "output": int(usage.get("output_tokens") or 0),
                }
            )

    async def _chat(self, gen: tracing.Step, body: dict[str, Any]) -> str:
        try:
            resp = await self._client.post(self._url, json=body, headers=self._headers)
            resp.raise_for_status()
            data = resp.json()
            if data.get("stop_reason") == "refusal":
                raise ValueError("anthropic refusal")
            text = "".join(
                str(b.get("text") or "") for b in data["content"] if b.get("type") == "text"
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            gen.update(level="ERROR", status_message=type(exc).__name__)
            raise LLMUnavailable from None
        gen.update(output=text)
        self._usage_anthropic(gen, data.get("usage"))
        return text

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        with self._generation("llm.complete", messages, max_tokens) as gen:
            return await self._chat(gen, self._body(messages, max_tokens))

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M:
        msgs = [ChatMessage("system", json_instruction(schema)), *messages]
        with self._generation(f"llm.json.{schema.__name__}", msgs, max_tokens) as gen:
            text = await self._chat(gen, self._body(msgs, max_tokens))
            try:
                return parse_json(_strip_fence(text), schema)
            except LLMBadOutput:
                gen.update(level="WARNING", status_message="output does not match schema")
                raise

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        with self._generation("llm.stream", messages, max_tokens, stream=True) as gen:
            parts: list[str] = []
            body = {**self._body(messages, max_tokens), "stream": True}
            usage: dict[str, Any] = {}
            try:
                async with self._client.stream(
                    "POST", self._url, json=body, headers=self._headers
                ) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = json.loads(line[5:].strip())
                        kind = data.get("type")
                        if kind == "error":
                            raise ValueError("anthropic stream error")
                        if kind == "message_start":
                            usage.update((data.get("message") or {}).get("usage") or {})
                        elif kind == "message_delta":
                            usage.update(data.get("usage") or {})
                            if (data.get("delta") or {}).get("stop_reason") == "refusal":
                                raise ValueError("anthropic refusal")
                        elif kind == "content_block_delta":
                            piece = (data.get("delta") or {}).get("text") or ""
                            if piece:
                                parts.append(piece)
                                yield piece
                self._usage_anthropic(gen, usage)
            except (httpx.HTTPError, ValueError) as exc:
                gen.update(level="ERROR", status_message=type(exc).__name__)
                raise LLMUnavailable from None
            else:
                gen.update(output="".join(parts))  # also when the reply is empty
            finally:
                if parts:  # nothing streamed: the step records why instead (FR-TRC-09)
                    gen.update(output="".join(parts))


def _strip_fence(text: str) -> str:
    """Claude may wrap JSON in a ```json fence; drop it before parsing."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t


type AnyLLM = OllamaLLM | OpenAICompatLLM | AnthropicLLM


def build_llm(settings: Settings) -> AnyLLM:
    if settings.llm_provider == "openai":
        return OpenAICompatLLM(settings)
    if settings.llm_provider == "anthropic":
        return AnthropicLLM(settings)
    return OllamaLLM(settings)


def build_fast_llm(settings: Settings) -> AnyLLM | None:
    """The agent's control-call model (D-0109); None when unset, so callers use the main one."""
    if settings.llm_provider == "openai":
        model = settings.llm_openai_fast_model
        return OpenAICompatLLM(settings, model=model) if model else None
    if settings.llm_provider == "anthropic":
        model = settings.llm_anthropic_fast_model
        return AnthropicLLM(settings, model=model) if model else None
    return OllamaLLM(settings, model=settings.llm_fast_model) if settings.llm_fast_model else None
