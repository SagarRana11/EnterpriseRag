"""Run summary (FR-EVL-10): metric means overall and by question type, refusal pass rate,
error count and turn latency percentiles. Means skip not-applicable and errored metrics
(AC-EVL-04)."""

import statistics
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from app.modules.evaluation.models import EvalResult
from app.modules.evaluation.schemas import METRICS, UNANSWERABLE, Metric


def _mean(values: Sequence[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _pct(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def _means(rows: Sequence[EvalResult]) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for m in METRICS:
        vals = [r.metrics[m.value]["value"] for r in rows if r.metrics.get(m.value)]
        out[m.value] = _mean([v for v in vals if v is not None])
    return out


def summarize(rows: Sequence[tuple[str, EvalResult]]) -> dict[str, Any]:
    by_type: dict[str, list[EvalResult]] = defaultdict(list)
    for item_type, r in rows:
        by_type[item_type].append(r)
    results = [r for _, r in rows]
    errors = sum(
        1 for r in results for v in r.metrics.values() if isinstance(v, dict) and v.get("error")
    )
    unanswerable = by_type.get(UNANSWERABLE, [])
    answered_unanswerable = sum(
        1 for r in unanswerable if r.metrics.get(Metric.REFUSAL.value, {}).get("value") == 0.0
    )
    means = _means(results)
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    return {
        "items": len(results),
        "means": means,
        "by_type": {t: {"items": len(rs), **_means(rs)} for t, rs in sorted(by_type.items())},
        "refusal_pass_rate": means[Metric.REFUSAL.value],
        "answered_unanswerable": answered_unanswerable,
        "errors": errors,
        "latency_ms": {"p50": _pct(latencies, 0.5), "p95": _pct(latencies, 0.95)},
    }
