"""FR-CK2-06: the contextualizer on the configured local LLM (Ollama) returns a short,
non-fallback blurb that names the chunk's topic."""

import asyncio

import pytest
import tiktoken

from app.core.ai.llm import build_llm
from app.core.config import load_settings
from app.modules.chunking.chunker import Chunk
from app.modules.chunking.contextualizer import contextualize

pytestmark = pytest.mark.integration

DOC = (
    "Suspicious Transaction Reporting Policy\n\n1. Scope\nThis policy covers suspicious "
    "transaction reports (STR) filed with the FIU.\n\n2. Withdrawal\nA relationship manager "
    "may ask the MLRO to withdraw a draft STR before filing. The MLRO decides and records why."
)
CHUNK = Chunk(
    text="A relationship manager may ask the MLRO to withdraw a draft STR before filing.",
    section=("Suspicious Transaction Reporting Policy", "2. Withdrawal"),
    page_start=1,
    page_end=1,
    kind="text",
)


def test_fr_ck2_06_live_llm_gives_blurb() -> None:
    settings = load_settings()
    llm = build_llm(settings)
    enc = tiktoken.get_encoding("cl100k_base")

    async def run() -> str:
        try:
            out = await contextualize(llm, enc, "STR Policy", DOC, [CHUNK], 100, 6000)
        finally:
            await llm.aclose()
        assert out.fallbacks == 0, "LLM unavailable or empty answer"
        return out.contexts[0].context

    blurb = asyncio.run(run())
    assert 0 < len(enc.encode(blurb)) <= 100
    assert "STR" in blurb or "suspicious" in blurb.lower() or "report" in blurb.lower()
