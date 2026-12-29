"""Exact answer metrics (spec 017, FR-EVL-07, FR-EVL-08): no LLM, fully deterministic."""

import re
import unicodedata
from collections.abc import Sequence
from typing import Any

from app.modules.evaluation.schemas import UNANSWERABLE, MetricValue

ANSWERING = frozenset({"answered", "partial"})
REFUSING = "no_info"


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"\s+", " ", text).strip()


def _doc_matches(code: str, citation: dict[str, Any]) -> bool:
    """D-0156: the golden `doc` is a document code; it must prefix the title or filename."""
    c = _norm(code)
    return any(_norm(str(citation.get(k) or "")).startswith(c) for k in ("title", "filename"))


def citation_accuracy(
    item_type: str, evidence: Sequence[dict[str, Any]], citations: Sequence[dict[str, Any]]
) -> MetricValue:
    """FR-EVL-07, D-0156: 1 when some citation is of a grade-3 evidence document and its chunk
    text holds every required string (golden evidence has no section field)."""
    if item_type == UNANSWERABLE:
        return MetricValue()
    main = [e for e in evidence if int(e.get("grade", 3)) == 3] or list(evidence)
    for ev in main:
        need = [_norm(s) for s in ev.get("all", [])]
        for cit in citations:
            text = _norm(str(cit.get("text") or ""))
            if _doc_matches(str(ev["doc"]), cit) and all(n in text for n in need):
                return MetricValue(value=1.0, reason=f"cited {ev['doc']} [{cit.get('n')}]")
    return MetricValue(value=0.0, reason="no citation matches the main evidence")


def refusal(item_type: str, outcome: str | None) -> MetricValue:
    """FR-EVL-08: unanswerable passes only on no_info; answerable only on answered/partial."""
    if item_type == UNANSWERABLE:
        ok = outcome == REFUSING
        return MetricValue(value=float(ok), reason=f"outcome {outcome} on unanswerable")
    ok = outcome in ANSWERING
    return MetricValue(value=float(ok), reason=f"outcome {outcome} on answerable")
