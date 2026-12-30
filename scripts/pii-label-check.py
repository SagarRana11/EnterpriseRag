#!/usr/bin/env python3
"""NFR-PII-05: how often a wrong label would weaken the action, on the labelled synthetic set in
docs/evaluation/pii. The local model only; no database. Usage, from backend/:
  uv run python ../scripts/pii-label-check.py --model qwen2.5:7b-instruct [--rules-only]
"""

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
SET = Path(__file__).resolve().parents[1] / "docs/evaluation/pii/labelled.txt"
MARK = re.compile(r"\[\[([^|\]]+)\|([A-Z_]+)\|([a-z_]+)\]\]")
THRESHOLDS = (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95)


def cases() -> list[tuple[str, str, str, list[tuple[int, int, str, str]]]]:
    out = []
    for block in SET.read_text().split("\n\n"):
        lines = [x for x in block.split("\n") if x and not x.startswith("#")]
        if not lines:
            continue
        category, heading = (x.strip() for x in lines[0].split("|", 1))
        text, spans, at = "", [], 0
        body = "\n".join(lines[1:])
        for m in MARK.finditer(body):
            text += body[at : m.start()]
            spans.append((len(text), len(text) + len(m[1]), m[2], m[3]))
            text += m[1]
            at = m.end()
        out.append((category, heading, text + body[at:], spans))
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5:7b-instruct")
    ap.add_argument("--rules-only", action="store_true")
    args = ap.parse_args()

    from app.core.ai.llm import OllamaLLM
    from app.core.guardrails.pii import DetectedTexts, Detection
    from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
    from app.modules.privacy import classify
    from app.modules.privacy.policy import PolicySet
    from app.modules.privacy.result import ReviewCopy, Rules
    from app.modules.privacy.schemas import Action, Label, Rule

    # Every label that a company could plausibly keep is kept, so a wrong one shows.
    weak = {Label.EMPLOYEE, Label.BUSINESS_CONTACT, Label.PUBLIC_FIGURE, Label.SAMPLE_DATA}
    kept = [
        Rule(entity=e, label=label, action=Action.KEEP)
        for e in ("PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS")
        for label in sorted(weak)
    ]
    policy = PolicySet(organisation=kept)
    llm = None
    if not args.rules_only:
        from types import SimpleNamespace

        settings = SimpleNamespace(
            llm_base_url=os.environ.get("OLLAMA_URL", "http://localhost:11434"),
            llm_max_tokens=600,
        )
        llm = OllamaLLM(settings, model=args.model, timeout_s=60)  # type: ignore[arg-type]

    rows = []
    started = time.perf_counter()
    for category, heading, text, spans in cases():
        element = ParsedElement(kind="text", text=text, page=1, section=[heading])
        copy = ReviewCopy(
            title="Document",
            filename="document.pdf",
            parsed=ParsedDocument(page_count=1, elements=[element]),
        )
        detections = [Detection(e, a, b, 1.0) for a, b, e, _ in spans]
        found = classify.locate(
            copy,
            DetectedTexts([detections if at == "e0" else [] for at in copy.texts], []),
        )
        found = classify.by_rules(copy, category, found)
        if llm is not None:
            rules = Rules(policy=policy, min_confidence=0.7)
            found = await classify.by_llm(llm, copy, category, found, rules, 20)
        rows += [
            {
                "via": f.via,
                "guess": f.label.value,
                "confidence": f.confidence,
                "truth": truth,
                "text": text[a:b],
            }
            for f, (a, b, _, truth) in zip(found, spans, strict=True)
        ]
    if llm is not None:
        await llm.aclose()

    def weakens(r: dict) -> bool:
        return Label(r["guess"]) in weak and Label(r["truth"]) not in weak

    total = len(rows)
    result = {
        "model": None if args.rules_only else args.model,
        "detections": total,
        "seconds": round(time.perf_counter() - started, 1),
        "decided_by": dict(Counter(r["via"] for r in rows)),
        "at_threshold": {},
    }
    for t in THRESHOLDS:
        used = [r for r in rows if r["confidence"] >= t and r["guess"] != "unknown"]
        bad = [r for r in used if weakens(r)]
        result["at_threshold"][str(t)] = {
            "decided": len(used),
            "correct": sum(r["guess"] == r["truth"] for r in used),
            "weaker": len(bad),
            "weaker_share": round(len(bad) / total, 4),
            "weaker_by": dict(Counter(r["via"] for r in bad)),
        }
    print(json.dumps(result, indent=1))
    for r in rows:
        if weakens(r):
            print("WEAKER", json.dumps(r))
    return 0


sys.exit(asyncio.run(main()))
