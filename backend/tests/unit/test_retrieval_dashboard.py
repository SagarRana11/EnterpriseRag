"""NFR-RET-03, AC-RET-08: the Grafana "Retrieval" dashboard is provisioned as code and queries
only metrics the retrieval module exports."""

import json
import re
from pathlib import Path

from app.modules.retrieval import telemetry

ROOT = Path(__file__).resolve().parents[3]


def test_ac_ret_08_dashboard_provisioned_and_uses_exported_metrics() -> None:
    provider = (ROOT / "monitoring/grafana/provisioning/dashboards/dashboards.yml").read_text()
    assert "/etc/grafana/dashboards" in provider
    assert (
        "./monitoring/grafana/dashboards:/etc/grafana/dashboards:ro"
        in (ROOT / "docker-compose.yml").read_text()
    )
    dash = json.loads((ROOT / "monitoring/grafana/dashboards/retrieval.json").read_text())
    assert dash["uid"] == "retrieval" and dash["title"] == "Retrieval"
    exprs = " ".join(t["expr"] for p in dash["panels"] for t in p["targets"])
    exported = {
        telemetry.SEARCH_SECONDS._name,
        telemetry.STAGE_SECONDS._name,
        telemetry.DEGRADED._name,
        telemetry.HITS._name,
    }
    used = {
        re.sub(r"_(bucket|sum|count|total)$", "", m)
        for m in re.findall(r"\b(retrieval_[a-z_]+)", exprs)
    }
    assert used <= {n.removesuffix("_total") for n in exported}
    assert "histogram_quantile(0.95, sum by (le) (rate(retrieval_search_duration_seconds" in exprs
    latency = next(p for p in dash["panels"] if p["id"] == 1)
    assert latency["fieldConfig"]["defaults"]["thresholds"]["steps"][1]["value"] == 1
