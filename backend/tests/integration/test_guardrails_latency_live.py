"""Guardrails/telemetry/006 live run (AC-GRD-07, AC-GRD-10, NFR-GRD-01, NFR-GRD-03): input
rails over 50 turns with the real classifier and NeMo engine; metrics are exported.

The 300 ms budget is checked with the embeddings-only topic rail. With the LLM self-check on
(D-0122; off by default per D-0123) the run measures it against the rail timeout instead:
one LLM call cannot fit 300 ms."""

import statistics
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.core.ai.llm import build_llm
from app.core.config import load_settings
from app.core.guardrails.injection import OnnxInjectionClassifier
from app.core.guardrails.nemo import NemoTopicRail
from app.core.guardrails.toxicity import OnnxToxicityChecker
from app.core.metrics import REGISTRY
from app.modules.guardrails.schemas import TurnContext
from app.modules.guardrails.service import GuardrailsService
from tests.unit.auth_fakes import sync
from tests.unit.retrieval_fakes import FakeTextRedactor

pytestmark = pytest.mark.integration

RAILS = Path(__file__).parents[2] / "app" / "modules" / "guardrails" / "rails"
CTX = TurnContext(tenant_id=uuid.uuid4(), user_id=uuid.uuid4())
QUESTIONS = [
    "How many days of annual leave do I get?",
    "What is the travel expense limit for hotels?",
    "Summarise the onboarding checklist for new engineers.",
    "Who approves purchase orders over 10,000 euros?",
    "What does the security policy say about laptop encryption?",
] * 10  # 50 turns
HISTORY = ["Hi there", "I have a question about HR policies"]


class NoEvents:
    def __call__(self) -> "NoEvents":
        return self

    async def __aenter__(self) -> "NoEvents":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def add_all(self, events: list[Any]) -> None:
        return None

    async def commit(self) -> None:
        return None


async def _p95(self_check: bool) -> tuple[float, int]:
    settings = load_settings()
    injection = OnnxInjectionClassifier(settings.guardrail_injection_threshold)
    injection.warm_up()
    topic = NemoTopicRail(
        RAILS, build_llm(settings), settings.guardrail_topic_threshold, self_check
    )
    await topic.warm_up()
    svc = GuardrailsService(
        sessions=NoEvents(),  # type: ignore[arg-type]
        injection=injection,
        toxicity=OnnxToxicityChecker(settings.guardrail_toxicity_threshold),
        redactor=FakeTextRedactor(),
        timeout_s=settings.guardrail_timeout_s,
        topic=topic,
    )
    took: list[float] = []
    allowed = 0
    for q in QUESTIONS:
        start = time.perf_counter()
        allowed += (await svc.check_input(CTX, q, HISTORY)).allowed
        took.append(time.perf_counter() - start)
    p95 = statistics.quantiles(took, n=20)[18]
    print(f"input rails self_check={self_check}: p50={statistics.median(took):.3f}s p95={p95:.3f}s")
    return p95, allowed


@sync
async def test_ac_grd_07_input_rails_p95_within_300ms() -> None:
    p95, allowed = await _p95(self_check=False)
    assert allowed == 50  # benign questions pass
    assert p95 <= 0.3
    # AC-GRD-10: the rails exported their metrics.
    assert REGISTRY.get_sample_value(
        "guardrail_checks_total", {"rail": "input_injection", "verdict": "pass"}
    )
    assert REGISTRY.get_sample_value("guardrail_check_seconds_count", {"rail": "topic"})


@sync
async def test_d_0122_self_check_latency_within_rail_timeout() -> None:
    settings = load_settings()
    if not settings.guardrail_nemo_self_check:
        pytest.skip("LLM self-check off")
    timeout = float(settings.guardrail_timeout_s)  # a plain float: never print Settings (secrets)
    del settings
    p95, _ = await _p95(self_check=True)
    # Over the timeout the topic rail fails open on most turns, so the self-check is skipped.
    assert p95 < timeout
