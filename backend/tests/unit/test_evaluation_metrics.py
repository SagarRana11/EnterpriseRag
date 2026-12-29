"""FR-EVL-05..09, BR-EVL-04, AC-EVL-03, AC-EVL-04: exact checks and the LLM judge."""

import asyncio
import logging
from typing import Any

import pytest

from app.core.ai.llm import OllamaLLM
from app.modules.evaluation import checks, judge
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import ENV

EVIDENCE = [
    {"doc": "TM-RULES-002", "all": ["TM-014", "INR 20,000"], "grade": 3},
    {"doc": "RC-POL-001", "all": ["L2"], "grade": 2},
]


def _cit(n: int, title: str, text: str, filename: str = "x.pdf") -> dict[str, Any]:
    return {"n": n, "title": title, "filename": filename, "text": text, "section": ["Rules"]}


def test_ac_evl_03_citation_match_by_document_and_text() -> None:
    cits = [
        _cit(1, "RC-POL-001 Policy", "escalate to L2"),
        _cit(2, "TM-RULES-002 Rule Book", "Rule TM-014 fires above INR 20,000 per day"),
    ]
    got = checks.citation_accuracy("fact", EVIDENCE, cits)
    assert (got.value, got.reason) == (1.0, "cited TM-RULES-002 [2]")


def test_ac_evl_03_citation_matches_filename_prefix_case_and_space_insensitive() -> None:
    cit = _cit(1, "Rules", "rule tm-014:  inr  20,000", filename="tm-rules-002_v3.pdf")
    assert checks.citation_accuracy("table", EVIDENCE, [cit]).value == 1.0


def test_ac_evl_03_citation_wrong_document_or_missing_text_is_zero() -> None:
    wrong_doc = _cit(1, "TM-RULES-009", "TM-014 at INR 20,000")
    missing = _cit(2, "TM-RULES-002", "TM-014 fires daily")
    secondary_only = _cit(3, "RC-POL-001", "escalate to L2")
    got = checks.citation_accuracy("fact", EVIDENCE, [wrong_doc, missing, secondary_only])
    assert got.value == 0.0


def test_ac_evl_03_citation_skipped_for_unanswerable() -> None:
    assert checks.citation_accuracy("unanswerable", [], []).value is None


@pytest.mark.parametrize(
    ("item_type", "outcome", "value"),
    [
        ("unanswerable", "no_info", 1.0),
        ("unanswerable", "answered", 0.0),
        ("unanswerable", "partial", 0.0),
        ("fact", "answered", 1.0),
        ("fact", "partial", 1.0),
        ("fact", "no_info", 0.0),
        ("fact", "blocked", 0.0),
    ],
)
def test_ac_evl_03_refusal_is_exact(item_type: str, outcome: str, value: float) -> None:
    assert checks.refusal(item_type, outcome).value == value


@sync
async def test_fr_evl_05_faithfulness_scores_with_sources_in_prompt() -> None:
    llm = FakeLLM(json_replies=['{"score": 0.75, "reason": "one claim unsupported"}'])
    j = judge.Judge(llm, 5)
    got = await j.faithfulness("answered", "TM-014 blocks", [_cit(1, "TM", "TM-014 text")])
    assert (got.value, got.reason, got.error) == (0.75, "one claim unsupported", None)
    prompt = llm.calls[0][1][1].content  # type: ignore[attr-defined]
    assert "[1] TM\nTM-014 text" in prompt and "ANSWER:\nTM-014 blocks" in prompt


@sync
async def test_fr_evl_05_faithfulness_skipped_unless_answered_and_zero_without_sources() -> None:
    j = judge.Judge(FakeLLM(), 5)
    assert (await j.faithfulness("no_info", "x", [])).value is None
    assert (await j.faithfulness("answered", "x", [])).value == 0.0


@sync
async def test_fr_evl_06_correctness_uses_golden_and_skips_unanswerable() -> None:
    llm = FakeLLM(json_replies=['{"score": 1, "reason": "all facts"}'])
    j = judge.Judge(llm, 5)
    assert (await j.correctness("unanswerable", "q", None, "a")).value is None
    got = await j.correctness("fact", "q?", "12 months", "It is 12 months.")
    assert got.value == 1.0
    assert "REFERENCE ANSWER:\n12 months" in llm.calls[0][1][1].content  # type: ignore[attr-defined]


@sync
async def test_ac_evl_04_judge_failure_is_error_not_score(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    j = judge.Judge(FakeLLM(fail=True), 5)
    got = await j.correctness("fact", "secret question", "gold", "secret answer")
    assert (got.value, got.error) == (None, "LLMUnavailable")
    bad = await judge.Judge(FakeLLM(json_replies=['{"score": 3}']), 5).faithfulness(
        "answered", "a", [_cit(1, "T", "t")]
    )
    assert bad.value is None and bad.error
    # NFR-EVL-04: logs carry the metric and cause, never question or answer text.
    logged = [str(vars(r)) for r in caplog.records]
    assert logged and all("secret" not in r for r in logged)
    assert "'metric': 'correctness'" in logged[0]


@sync
async def test_fr_evl_09_judge_timeout_is_error() -> None:
    class Slow(FakeLLM):
        async def complete_json(self, messages, schema, max_tokens=None):  # type: ignore[no-untyped-def]
            await asyncio.sleep(1)

    got = await judge.Judge(Slow(), 0.01).correctness("fact", "q", "g", "a")
    assert got.error == "TimeoutError"


def test_br_evl_04_judge_is_ollama_even_with_cloud_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import load_settings

    _set_env(monkeypatch, {**ENV, "LLM_PROVIDER": "openai", "OPENAI_API_KEY": "k"})
    j = judge.build_judge(load_settings())
    assert isinstance(j._llm, OllamaLLM) and j.model == "qwen2.5:7b-instruct"
