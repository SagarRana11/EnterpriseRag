"""AC-AGT-02: the classifier on local Ollama (qwen2.5:7b-instruct) labels at least 18 of 20
fixed sample messages correctly. Only the classify node runs (search is never reached)."""

import asyncio
import uuid

import pytest

from app.core.ai.llm import OllamaLLM
from app.core.config import load_settings
from app.modules.access.schemas import Scope
from app.modules.agent.schemas import DoneEvent, HistoryTurn, Intent, SourceKind, TurnInput
from app.modules.agent.service import AgentService
from app.modules.retrieval.schemas import Hit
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


TABLE, GRAPH = SourceKind.TABLE, SourceKind.GRAPH
SOURCE_SAMPLES: list[tuple[str, SourceKind | None]] = [
    ("What is the total outstanding of the West region?", TABLE),
    ("Which branch has the highest home loan exposure?", TABLE),
    ("How many branches have a delinquency above 6%?", TABLE),
    ("What is the average interest rate across products?", TABLE),
    ("List the five largest exposures by outstanding amount.", TABLE),
    ("Which documents refer to the Collateral Valuation Policy?", GRAPH),
    ("What does the Credit Committee approve?", GRAPH),
    ("Which procedures are affected if the leave policy changes?", GRAPH),
    ("Who is responsible for the incident process and what is it connected to?", GRAPH),
    ("What are the steps to reset my VPN password?", None),
    ("Explain the purpose of the loan restructuring procedure.", None),
    ("What should I tell a customer whose card was stolen?", None),
]


class _Source:
    """Says that it was asked; finds nothing."""

    def __init__(self) -> None:
        self.asked = False

    async def available(self, tenant_id: uuid.UUID, scope: Scope) -> bool:
        return True

    async def answer(self, tenant_id: uuid.UUID, question: str, scope: Scope) -> list[Hit]:
        self.asked = True
        return []


async def _classify(svc: AgentService, msg: str, history: bool) -> Intent:
    turn = TurnInput(tenant_id=T, message=msg, recent=HISTORY if history else [])
    async for e in svc.run_turn(turn):
        if isinstance(e, DoneEvent):
            return e.intent
    raise AssertionError("no done event")


def test_fr_tsq_08_fr_grf_09_the_right_source_is_asked() -> None:
    settings = load_settings()
    if settings.llm_provider != "local":
        pytest.skip("runs on the local provider")
    llm = OllamaLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))

    async def run() -> list[tuple[str, SourceKind | None, list[SourceKind]]]:
        out = []
        try:
            for message, want in SOURCE_SAMPLES:
                sources = {TABLE: _Source(), GRAPH: _Source()}
                svc = AgentService(llm, FakeSearch(), answer_max_tokens=8, sources=sources)
                await _classify(svc, message, False)
                out.append((message, want, [k for k, s in sources.items() if s.asked]))
            return out
        finally:
            await llm.aclose()

    results = asyncio.run(run())
    for r in results:
        print(r)  # noqa: T201
    # An extra source costs time, not a wrong answer; a missing one loses the evidence.
    missed = [(m, w, got) for m, w, got in results if w is not None and w not in got]
    needless = [m for m, w, got in results if w is None and got]
    assert (len(missed) <= 1, len(needless) <= 1) == (True, True), (missed, needless)


@pytest.mark.parametrize("with_sources", [False, True])
def test_ac_agt_02_classifier_sample_set(with_sources: bool) -> None:
    settings = load_settings()
    if settings.llm_provider != "local":
        pytest.skip("runs on the local provider")
    llm = OllamaLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))
    # Search returns nothing and small talk / answers are cheap; only the intent matters.
    sources = {TABLE: _Source(), GRAPH: _Source()} if with_sources else None
    svc = AgentService(llm, FakeSearch(), answer_max_tokens=8, sources=sources)

    async def run() -> list[tuple[str, Intent, Intent]]:
        try:
            return [(m, want, await _classify(svc, m, h)) for m, want, h in SAMPLES]
        finally:
            await llm.aclose()

    results = asyncio.run(run())
    wrong = [(m, w.value, g.value) for m, w, g in results if w != g]
    assert len(results) - len(wrong) >= 18, wrong
