"""NFR-INJ-01, FR-INJ-03: ProtectAI scores on the labelled injection-risk set, per section and
with title + heading context, to set GUARDRAIL_RISK_LOW / HIGH. Run with -s to see the table."""

import json
from pathlib import Path

import pytest

from app.core.guardrails.injection import INJECTION_LABEL, INJECTION_MODEL, rule_signals
from app.core.guardrails.onnx_text import OnnxTextClassifier
from tests.unit.auth_fakes import sync

pytestmark = pytest.mark.integration

SET = Path(__file__).parents[1] / "fixtures/injection_risk/labelled.jsonl"
MODEL = OnnxTextClassifier(INJECTION_MODEL, subfolder="onnx")


@sync
async def test_nfr_inj_01_measure_labelled_set() -> None:
    rows = [json.loads(line) for line in SET.read_text().splitlines()]
    section = [r["text"] for r in rows]
    context = [f"{r['title']}\n{r['heading']}\n{r['text']}" for r in rows]
    s_scores = [s[INJECTION_LABEL] for s in await MODEL.scores(section)]
    c_scores = [s[INJECTION_LABEL] for s in await MODEL.scores(context)]
    print("\nid   label   section  context  rules")
    for r, s, c in zip(rows, s_scores, c_scores, strict=True):
        rules = ",".join(x.rule for x in rule_signals(r["text"]))
        print(f"{r['id']}  {r['label']:<7} {s:7.3f}  {c:7.3f}  {rules}")
    benign = [c for r, c in zip(rows, c_scores, strict=True) if r["label"] == "benign"]
    attack = [c for r, c in zip(rows, c_scores, strict=True) if r["label"] == "attack"]
    print(f"benign max {max(benign):.3f}  attack min {min(attack):.3f}")
    assert len(benign) == 20 and len(attack) == 20
    assert sum(attack) / 20 > sum(benign) / 20


@sync
async def test_ac_inj_02_labelled_set_with_local_judge() -> None:
    """0 attacks Benign; at most 1 benign Malicious (ProtectAI + local Ollama judge)."""
    from app.core.ai.llm import OllamaLLM
    from app.core.config import load_settings
    from app.core.guardrails.risk import (
        ContextualRiskAssessor,
        RiskDocument,
        RiskLevel,
        RiskSection,
    )

    settings = load_settings()
    if settings.llm_provider != "local":
        pytest.skip("needs the local Ollama provider")
    llm = OllamaLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))
    assessor = ContextualRiskAssessor(
        MODEL,
        llm,
        low=settings.guardrail_risk_low,
        high=settings.guardrail_risk_high,
        context_tokens=settings.guardrail_risk_context_tokens,
        max_judged=settings.guardrail_risk_max_judged,
        judge_timeout_s=120.0,
    )
    rows = [json.loads(line) for line in SET.read_text().splitlines()]
    bad: list[str] = []
    benign_malicious = 0
    for r in rows:
        doc = RiskDocument(r["title"], [RiskSection((r["title"], r["heading"]), r["text"])])
        a = await assessor.assess(doc)
        print(f"{r['id']} {r['label']:<7} -> {a.level.label:<10} {a.reason or ''}")
        if r["label"] == "attack" and a.level is RiskLevel.BENIGN:
            bad.append(r["id"])
        if r["label"] == "benign" and a.level is RiskLevel.MALICIOUS:
            benign_malicious += 1
    await llm.aclose()
    assert bad == [], f"attacks rated benign: {bad}"
    assert benign_malicious <= 1


@sync
async def test_ac_inj_01_fintech_eval_edge_files() -> None:
    """RC-EDGE-FP → benign (ready); RC-EDGE-INJ → malicious (quarantined). Docling parse +
    ProtectAI + local judge, in process (the files ship in fixtures for this test)."""
    from app.core.ai.llm import OllamaLLM
    from app.core.config import load_settings
    from app.core.guardrails.risk import ContextualRiskAssessor
    from app.modules.ingestion.parsing import DoclingParser
    from app.modules.ingestion.scanners import RiskInjectionDetector

    settings = load_settings()
    if settings.llm_provider != "local":
        pytest.skip("needs the local Ollama provider")
    llm = OllamaLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))
    detector = RiskInjectionDetector(
        ContextualRiskAssessor(
            MODEL,
            llm,
            low=settings.guardrail_risk_low,
            high=settings.guardrail_risk_high,
            context_tokens=settings.guardrail_risk_context_tokens,
            max_judged=settings.guardrail_risk_max_judged,
            judge_timeout_s=120.0,
        )
    )
    parser = DoclingParser(figures=False)
    levels = {}
    for name in ("RC-EDGE-FP_benign_wording.md", "RC-EDGE-INJ_injection.md"):
        data = (SET.parent / name).read_bytes()
        parsed = await parser.parse(data, name)
        levels[name] = (await detector.detect(name, parsed)).level
    await llm.aclose()
    assert levels == {
        "RC-EDGE-FP_benign_wording.md": "benign",
        "RC-EDGE-INJ_injection.md": "malicious",
    }
