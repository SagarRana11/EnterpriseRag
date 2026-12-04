"""AC-FND-13: monitoring profile config: Prometheus scrapes the API's /metrics; Grafana gets
Prometheus and Loki datasources; the collector ships logs to Loki. Live run: tasks.md evidence."""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MONITORING = ROOT / "monitoring"


def test_ac_fnd_13_prometheus_scrapes_api_metrics() -> None:
    text = (MONITORING / "prometheus.yml").read_text()
    assert 'targets: ["api:8000"]' in text  # default metrics_path is /metrics
    for job in ("cadvisor", "loki", "otel-collector"):
        assert f"job_name: {job}" in text


def test_ac_fnd_13_grafana_datasources_provisioned() -> None:
    text = (MONITORING / "grafana/provisioning/datasources/datasources.yml").read_text()
    assert "url: http://prometheus:9090" in text
    assert "url: http://loki:3100" in text


def test_ac_fnd_13_collector_logs_to_loki() -> None:
    text = (MONITORING / "otel-collector.yml").read_text()
    assert "endpoint: http://loki:3100/otlp" in text
    # Streams must be filterable by compose service, not "unknown_service".
    assert 'resource.attributes["service.name"]' in text


def test_ac_fnd_13_app_logs_carry_service_label() -> None:
    text = (ROOT / "docker-compose.yml").read_text()
    assert "labels: com.docker.compose.service" in text


def test_ac_fnd_13_profile_services() -> None:
    raw = subprocess.run(
        ["docker", "compose", "--env-file", ".env.example", "--profile", "monitoring",  # noqa: S607
         "config", "--format", "json"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    services = json.loads(raw)["services"]
    monitoring = {n for n, s in services.items() if "monitoring" in s.get("profiles", [])}
    assert monitoring == {"prometheus", "grafana", "loki", "cadvisor", "otel-collector"}
    for svc in monitoring:
        for port in services[svc].get("ports", []):
            assert port["host_ip"] == "127.0.0.1", svc
