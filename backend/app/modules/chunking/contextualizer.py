"""Contextual chunking (FR-CK2-06, FR-CK2-08): a short LLM blurb placing each chunk in its
document, prepended to the embedded and BM25 text only (BR-CK2-01). Input is the redacted
parsed text (BR-CK2-02). Any LLM failure falls back to the heading path, so indexing goes on."""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.ai.llm import LLM, ChatMessage, LLMBadOutput, LLMUnavailable
from app.modules.chunking.chunker import Chunk, Tokenizer

logger = logging.getLogger(__name__)

_SYSTEM = (
    "You situate a chunk within its document to improve search retrieval. Reply with one or "
    "two plain sentences naming what the chunk is about, using the document's terms and "
    "everyday synonyms. No preamble, no quotes.\n\n<document>\n{doc}\n</document>"
)


@dataclass(frozen=True)
class ChunkContext:
    context: str
    fallback: bool


@dataclass(frozen=True)
class Contexts:
    contexts: list[ChunkContext]
    fallbacks: int


def heading_context(title: str, chunk: Chunk) -> str:
    return " > ".join([p for p in (title, *chunk.section) if p])


# Word cuts approximate the token budget (TD for exact token slicing).
def _truncate(text: str, tokenizer: Tokenizer, budget: int) -> str:
    # Head and tail keep the title, scope and closing sections of an over-long document.
    if len(tokenizer.encode(text)) <= budget:
        return text
    words = text.split()
    half = max(budget // 2, 1)
    return " ".join([*words[:half], "...", *words[-half:]])


def _cut(text: str, tokenizer: Tokenizer, max_tokens: int) -> str:
    text = " ".join(text.split())
    if len(tokenizer.encode(text)) <= max_tokens:
        return text
    return " ".join(text.split()[:max_tokens])


async def contextualize(
    llm: LLM,
    tokenizer: Tokenizer,
    title: str,
    document_text: str,
    chunks: Sequence[Chunk],
    max_tokens: int,
    doc_budget_tokens: int,
    concurrency: int = 1,
) -> Contexts:
    # Same system prefix for every chunk of a document, so provider prompt caching applies.
    system = ChatMessage(
        "system", _SYSTEM.format(doc=_truncate(document_text, tokenizer, doc_budget_tokens))
    )
    gate = asyncio.Semaphore(concurrency)  # D-0147: at most the model's parallel slots

    async def one(chunk: Chunk) -> ChunkContext:
        user = ChatMessage("user", f"<chunk>\n{chunk.text}\n</chunk>")
        try:
            async with gate:
                reply = await llm.complete([system, user], max_tokens=max_tokens)
            blurb = _cut(reply, tokenizer, max_tokens)
        except (LLMUnavailable, LLMBadOutput) as exc:
            logger.info("chunk context fallback cause=%s", type(exc).__name__)
            blurb = ""
        if blurb:
            return ChunkContext(blurb, fallback=False)
        return ChunkContext(heading_context(title, chunk), fallback=True)

    out = list(await asyncio.gather(*(one(c) for c in chunks)))
    return Contexts(out, sum(c.fallback for c in out))
