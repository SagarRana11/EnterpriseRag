"""Run report and gate (spec 017, FR-EVL-11, FR-EVL-12, NFR-EVL-03)."""

from collections.abc import Sequence
from typing import Any

from app.modules.evaluation.schemas import EXACT_METRICS, METRICS, ResultOut, RunOut

FAILED_ITEMS_LIMIT = 50


def gate(
    summary: dict[str, Any],
    baseline: dict[str, Any] | None,
    max_drop: float,
    judge_trusted: bool,
) -> dict[str, Any]:
    """FR-EVL-12: fails when a gated metric mean drops by more than `max_drop` against the
    baseline, or when any unanswerable item is answered. NFR-EVL-03: judge metrics gate only
    once the judge is trusted; until then their deltas are reported but never fail."""
    gated = [m for m in METRICS if judge_trusted or m in EXACT_METRICS]
    reasons: list[str] = []
    deltas: dict[str, float | None] = {}
    for m in METRICS:
        now = summary["means"].get(m.value)
        before = (baseline or {}).get("means", {}).get(m.value)
        delta = round(now - before, 4) if now is not None and before is not None else None
        deltas[m.value] = delta
        if m in gated and delta is not None and delta < -max_drop:
            reasons.append(f"{m.value} dropped {abs(delta):.3f} (> {max_drop})")
    if summary.get("answered_unanswerable", 0) > 0:
        reasons.append(f"{summary['answered_unanswerable']} unanswerable item(s) answered")
    return {
        "passed": not reasons,
        "reasons": reasons,
        "deltas": deltas if baseline is not None else None,
        "gated_metrics": [m.value for m in gated],
        "max_drop": max_drop,
    }


def _failed(results: Sequence[ResultOut]) -> list[dict[str, Any]]:
    """Items with a metric below 0.5 or errored, with the judge/check reasons."""
    out = []
    for r in results:
        bad = {
            k: (v.error and f"error: {v.error}") or v.reason
            for k, v in r.metrics.items()
            if v.error or (v.value is not None and v.value < 0.5)
        }
        if bad:
            out.append({"id": r.item_key, "type": r.type, "outcome": r.outcome, "metrics": bad})
    return out[:FAILED_ITEMS_LIMIT]


def build(
    run: RunOut,
    results: Sequence[ResultOut],
    baseline: RunOut | None,
    max_drop: float,
    judge_trusted: bool,
) -> dict[str, Any]:
    summary = run.summary or {"means": {}}
    report: dict[str, Any] = {
        "run": {"id": str(run.id), "label": run.label, "status": run.status.value},
        "summary": summary,
        "failed_items": _failed(results),
    }
    report["baseline"] = str(baseline.id) if baseline else None
    report["gate"] = gate(summary, baseline.summary if baseline else None, max_drop, judge_trusted)
    return report


def _fmt(v: float | None) -> str:
    return "-" if v is None else f"{v:.3f}"


def markdown(report: dict[str, Any]) -> str:
    s, g = report["summary"], report["gate"]
    lines = [
        f"# Answer evaluation: {report['run']['label'] or report['run']['id']}",
        "",
        f"Status: {report['run']['status']}. Items: {s.get('items', 0)}. "
        f"Errors: {s.get('errors', 0)}. Latency p50/p95 ms: "
        f"{(s.get('latency_ms') or {}).get('p50')}/{(s.get('latency_ms') or {}).get('p95')}.",
        "",
        "| metric | mean | delta |",
        "|---|---|---|",
    ]
    deltas = g.get("deltas") or {}
    for m in METRICS:
        lines.append(
            f"| {m.value} | {_fmt(s['means'].get(m.value))} | {_fmt(deltas.get(m.value))} |"
        )
    lines += ["", "| type | items | " + " | ".join(m.value for m in METRICS) + " |"]
    lines.append("|---" * (len(METRICS) + 2) + "|")
    for t, row in (s.get("by_type") or {}).items():
        vals = " | ".join(_fmt(row.get(m.value)) for m in METRICS)
        lines.append(f"| {t} | {row['items']} | {vals} |")
    verdict = "PASS" if g["passed"] else "FAIL"
    lines += ["", f"Gate: **{verdict}** (gated: {', '.join(g['gated_metrics'])})"]
    lines += [f"- {r}" for r in g["reasons"]]
    if report["failed_items"]:
        lines += ["", "## Failed items", ""]
        for f in report["failed_items"]:
            why = "; ".join(f"{k}: {v}" for k, v in f["metrics"].items())
            lines.append(f"- {f['id']} ({f['type']}, {f['outcome']}): {why}")
    return "\n".join(lines) + "\n"
