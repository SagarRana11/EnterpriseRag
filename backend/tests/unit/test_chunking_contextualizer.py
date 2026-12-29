"""Contextualizer: an LLM blurb per chunk, with a heading-path fallback (FR-CK2-06, FR-CK2-08)."""

from collections.abc import AsyncIterator, Sequence

import pytest
from pydantic import BaseModel

from app.core.ai.llm import ChatMessage, LLMBadOutput, LLMUnavailable
from app.modules.chunking.chunker import Chunk
from app.modules.chunking.contextualizer import contextualize, heading_context
from tests.unit.auth_fakes import sync


class _Words:
    def encode(self, text: str) -> list[int]:
        return list(range(len(text.split())))

    def decode(self, tokens: list[int]) -> str:
        raise NotImplementedError


class _FakeLLM:
    model = "fake"

    def __init__(self, answers: list[str | Exception]) -> None:
        self.answers = answers
        self.calls: list[Sequence[ChatMessage]] = []

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        self.calls.append(messages)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    async def complete_json[M: BaseModel](
        self, messages: Sequence[ChatMessage], schema: type[M], max_tokens: int | None = None
    ) -> M:
        raise NotImplementedError

    def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        raise NotImplementedError


def _chunk(text: str, section: tuple[str, ...] = ("Policy", "Escalation")) -> Chunk:
    return Chunk(text=text, section=section, page_start=1, page_end=1, kind="text")


def test_fr_ck2_08_heading_context_uses_title_and_section() -> None:
    assert heading_context("KYC Policy", _chunk("x")) == "KYC Policy > Policy > Escalation"
    assert heading_context("KYC Policy", _chunk("x", ())) == "KYC Policy"


@sync
async def test_fr_ck2_06_blurb_per_chunk_from_document_and_chunk() -> None:
    llm = _FakeLLM(["  Manager may withdraw an STR.  ", "Second blurb."])
    chunks = [_chunk("RM may request withdrawal of the STR."), _chunk("Other.")]
    out = await contextualize(llm, _Words(), "Doc", "full document text", chunks, 100, 6000)
    assert [r.context for r in out.contexts] == ["Manager may withdraw an STR.", "Second blurb."]
    assert out.fallbacks == 0
    prompt = " ".join(m.content for m in llm.calls[0])
    assert "full document text" in prompt
    assert "RM may request withdrawal of the STR." in prompt


@pytest.mark.parametrize("failure", [LLMUnavailable(), LLMBadOutput(), ""])
@sync
async def test_fr_ck2_08_failure_or_empty_falls_back_to_heading_path(
    failure: Exception | str,
) -> None:
    llm = _FakeLLM([failure])
    out = await contextualize(llm, _Words(), "Doc", "text", [_chunk("c")], 100, 6000)
    assert out.contexts[0].context == "Doc > Policy > Escalation"
    assert out.contexts[0].fallback
    assert out.fallbacks == 1


@sync
async def test_fr_ck2_06_blurb_cut_to_max_tokens() -> None:
    llm = _FakeLLM([" ".join(["w"] * 50)])
    out = await contextualize(llm, _Words(), "Doc", "text", [_chunk("c")], 10, 6000)
    assert len(out.contexts[0].context.split()) == 10


@sync
async def test_fr_ck2_06_long_document_truncated_to_budget() -> None:
    llm = _FakeLLM(["b"])
    doc = " ".join(f"w{i}" for i in range(1000))
    await contextualize(llm, _Words(), "Doc", doc, [_chunk("c")], 100, 100)
    prompt = llm.calls[0][0].content
    assert "w0 " in prompt and "w999" in prompt and "w500 " not in prompt


@sync
async def test_fr_ck2_06_no_chunks_no_calls() -> None:
    llm = _FakeLLM([])
    out = await contextualize(llm, _Words(), "Doc", "text", [], 100, 6000)
    assert out.contexts == [] and llm.calls == []


@sync
async def test_d0147_parallel_calls_capped_and_order_kept() -> None:
    import asyncio

    live = peak = 0

    class _Slow(_FakeLLM):
        async def complete(
            self, messages: Sequence[ChatMessage], max_tokens: int | None = None
        ) -> str:
            nonlocal live, peak
            live += 1
            peak = max(peak, live)
            await asyncio.sleep(0.01)
            live -= 1
            return f"about {messages[-1].content.split()[1]}"

    chunks = [_chunk(f"c{i}") for i in range(6)]
    out = await contextualize(_Slow([]), _Words(), "Doc", "text", chunks, 100, 6000, 2)
    assert peak == 2
    assert [c.context for c in out.contexts] == [f"about c{i}" for i in range(6)]
