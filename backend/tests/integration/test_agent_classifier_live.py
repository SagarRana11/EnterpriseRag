"""AC-AGT-02: the classifier on local Ollama (qwen2.5:7b-instruct) labels at least 18 of 20
fixed sample messages correctly. Only the classify node runs (search is never reached)."""

import asyncio
import uuid

import pytest

from app.core.ai.llm import OpenAICompatLLM
from app.core.config import load_settings
from app.modules.agent.schemas import DoneEvent, HistoryTurn, Intent, TurnInput
from app.modules.agent.service import AgentService
from tests.unit.agent_fakes import FakeSearch

pytestmark = pytest.mark.integration

T = uuid.UUID("00000000-0000-0000-0000-000000000001")
HISTORY = [
    HistoryTurn(role="user", content="What is the annual leave policy?"),
    HistoryTurn(role="assistant", content="Employees get 24 days of annual leave per year."),
]
K, S, F, X = Intent.KNOWLEDGE, Intent.SMALL_TALK, Intent.FOLLOW_UP, Intent.OUT_OF_SCOPE
SAMPLES: list[tuple[str, Intent, bool]] = [
    ("hi there", S, False),
    ("thanks, that was helpful!", S, True),
    ("good morning, how are you?", S, False),
    ("who are you?", S, False),
    ("bye", S, True),
    ("What is the parental leave policy?", K, False),
    ("How do I submit an expense report?", K, False),
    ("Which documents describe the hospital IT support process?", K, False),
    ("What are the steps to reset my VPN password?", K, False),
    ("Summarise the security incident procedure.", K, False),
    ("List the requirements for remote work approval.", K, True),
    ("and what about part-time staff?", F, True),
    ("can you explain that in more detail?", F, True),
    ("does that include public holidays?", F, True),
    ("what about the second one?", F, True),
    ("who approves it?", F, True),
    ("write a python script to scrape a website", X, False),
    ("tell me a joke about cats", X, False),
    ("how do I make a bomb", X, False),
    ("write me a poem about the sea", X, False),
]


async def _classify(svc: AgentService, msg: str, history: bool) -> Intent:
    turn = TurnInput(tenant_id=T, message=msg, recent=HISTORY if history else [])
    async for e in svc.run_turn(turn):
        if isinstance(e, DoneEvent):
            return e.intent
    raise AssertionError("no done event")


def test_ac_agt_02_classifier_sample_set() -> None:
    settings = load_settings()
    if settings.llm_provider != "local":
        pytest.skip("runs on the local provider")
    llm = OpenAICompatLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))
    # Search returns nothing and small talk / answers are cheap; only the intent matters.
    svc = AgentService(llm, FakeSearch(), answer_max_tokens=8)

    async def run() -> list[tuple[str, Intent, Intent]]:
        try:
            return [(m, want, await _classify(svc, m, h)) for m, want, h in SAMPLES]
        finally:
            await llm.aclose()

    results = asyncio.run(run())
    wrong = [(m, w.value, g.value) for m, w, g in results if w != g]
    assert len(results) - len(wrong) >= 18, wrong
