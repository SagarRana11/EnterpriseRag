"""AC-FND-14: /metrics exposes request count and latency; a request produces an OTel span;
log lines are valid JSON and security events carry event_type=security."""

import io
import json
import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.util._once import Once
from pydantic import SecretStr
from starlette.testclient import TestClient

from app.core import telemetry
from app.core.config import Settings
from app.core.logging import JsonFormatter, configure_logging, security_logger
from app.core.metrics import REGISTRY, metrics_middleware
from app.core.metrics import router as metrics_router
from app.core.telemetry import configure_telemetry, instrument_app, shutdown_telemetry


def _settings(endpoint: str | None = None) -> Settings:
    return Settings(
        database_url="x",
        redis_url="x",
        qdrant_url="x",
        neo4j_url="x",
        neo4j_user="u",
        neo4j_password=SecretStr("p"),
        jwt_secret=SecretStr("x" * 32),
        s3_endpoint_url="http://h",
        s3_access_key="a",
        s3_secret_key=SecretStr("x"),
        clamav_host="h",
        otel_exporter_otlp_endpoint=endpoint,
    )


@pytest.fixture(autouse=True)
def _fresh_global_provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # L-0007: the global provider can be set once per process; reset it for each test.
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", None)
    monkeypatch.setattr(trace, "_TRACER_PROVIDER_SET_ONCE", Once())
    yield
    shutdown_telemetry()


def _app() -> FastAPI:
    app = FastAPI()
    app.middleware("http")(metrics_middleware)
    instrument_app(app)
    app.include_router(metrics_router)

    @app.get("/items/{item_id}")
    async def item(item_id: int) -> dict[str, int]:
        return {"id": item_id}

    return app


def _sample(name: str, labels: dict[str, str]) -> float:
    value = REGISTRY.get_sample_value(name, labels)
    return value or 0.0


def test_ac_fnd_14_metrics_count_and_latency_by_route_template() -> None:
    client = TestClient(_app())
    labels = {"method": "GET", "route": "/items/{item_id}", "status": "200"}
    before = _sample("http_requests_total", labels)
    before_lat = _sample(
        "http_request_duration_seconds_count", {"method": "GET", "route": "/items/{item_id}"}
    )

    assert client.get("/items/1").status_code == 200
    assert client.get("/items/2").status_code == 200

    assert _sample("http_requests_total", labels) == before + 2
    assert (
        _sample(
            "http_request_duration_seconds_count", {"method": "GET", "route": "/items/{item_id}"}
        )
        == before_lat + 2
    )
    body = client.get("/metrics")
    assert body.status_code == 200
    assert "text/plain" in body.headers["content-type"]
    assert 'http_requests_total{method="GET",route="/items/{item_id}",status="200"}' in body.text
    assert "http_request_duration_seconds_bucket" in body.text
    # Raw IDs must not become labels.
    assert 'route="/items/1"' not in body.text


def test_ac_fnd_14_unknown_paths_share_one_label() -> None:
    client = TestClient(_app())
    labels = {"method": "GET", "route": "unmatched", "status": "404"}
    before = _sample("http_requests_total", labels)
    client.get("/nope/a")
    client.get("/nope/b")
    assert _sample("http_requests_total", labels) == before + 2


def test_ac_fnd_14_request_produces_otel_span() -> None:
    exporter = InMemorySpanExporter()
    configure_telemetry(_settings(), "test-svc", processor=SimpleSpanProcessor(exporter))
    client = TestClient(_app())

    client.get("/items/7")
    client.get("/metrics")

    server = [s for s in exporter.get_finished_spans() if s.kind == trace.SpanKind.SERVER]
    assert [s.name for s in server] == ["GET /items/{item_id}"]
    assert server[0].resource.attributes["service.name"] == "test-svc"


def test_ac_fnd_14_no_exporter_without_endpoint() -> None:
    provider = configure_telemetry(_settings(), "svc")
    processors = provider._active_span_processor._span_processors
    assert processors == ()


def test_ac_fnd_14_otlp_exporter_with_endpoint() -> None:
    provider = configure_telemetry(_settings("http://collector:4318/"), "svc")
    (processor,) = provider._active_span_processor._span_processors
    exporter = processor._batch_processor._exporter  # type: ignore[attr-defined]
    assert exporter._endpoint == "http://collector:4318/v1/traces"
    assert telemetry.tracer_provider() is provider


def test_ac_fnd_14_blank_endpoint_is_unset() -> None:
    assert _settings("  ").otel_exporter_otlp_endpoint is None


def _capture(logger: logging.Logger) -> tuple[io.StringIO, logging.Handler]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    return stream, handler


def test_ac_fnd_14_log_lines_are_json_with_extra_fields() -> None:
    log = logging.getLogger("test.json")
    log.setLevel(logging.INFO)
    stream, handler = _capture(log)
    try:
        log.info("hello %s", "world", extra={"request_id": "r1", "level": "x"})
        try:
            raise ValueError("boom")
        except ValueError:
            log.exception("failed")
    finally:
        log.removeHandler(handler)

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert lines[0]["message"] == "hello world"
    assert lines[0]["level"] == "INFO"
    assert lines[0]["logger"] == "test.json"
    assert lines[0]["request_id"] == "r1"
    assert lines[0]["extra_level"] == "x"
    assert "event_type" not in lines[0]
    assert "ValueError: boom" in lines[1]["exc_info"]


def test_ac_fnd_14_security_events_tagged() -> None:
    log = security_logger()
    log.setLevel(logging.INFO)
    stream, handler = _capture(log)
    try:
        log.warning("login failed", extra={"user_id": "u1"})
    finally:
        log.removeHandler(handler)

    line = json.loads(stream.getvalue())
    assert line["event_type"] == "security"
    assert line["user_id"] == "u1"


def test_ac_fnd_14_configure_logging_single_json_handler() -> None:
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    arq = logging.getLogger("arq")
    arq.addHandler(logging.StreamHandler(io.StringIO()))
    arq.propagate = False
    try:
        configure_logging("INFO")
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
        # TD-0010: arq's own handler removed; records reach root once.
        assert arq.handlers == []
        assert arq.propagate is True
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def test_ac_fnd_14_langfuse_reuses_core_provider() -> None:
    # TD-0012: Langfuse must not replace the process tracer provider.
    from app.core.tracing import _langfuse_client

    provider = configure_telemetry(_settings(), "svc")
    settings = _settings().model_copy(
        update={
            "langfuse_public_key": "pk-test",
            "langfuse_secret_key": SecretStr("sk-test"),
            "langfuse_host": "http://127.0.0.1:9",
        }
    )
    client = _langfuse_client(settings)
    try:
        assert trace.get_tracer_provider() is provider
        names = [type(p).__name__ for p in provider._active_span_processor._span_processors]
        assert "LangfuseSpanProcessor" in names
    finally:
        client.shutdown()


def test_ac_fnd_14_main_app_serves_metrics() -> None:
    from app.main import app

    # L-0006: call the endpoint; no lifespan, so no settings or backends are needed.
    response = TestClient(app).get("/metrics")
    assert response.status_code == 200
    assert "http_request_duration_seconds" in response.text
    assert "/metrics" not in app.openapi()["paths"]  # hidden from the API schema


def test_ac_fnd_14_unknown_methods_share_one_label() -> None:
    client = TestClient(_app())
    labels = {"method": "other", "route": "unmatched", "status": "404"}
    before = _sample("http_requests_total", labels)
    client.request("FOO", "/x")
    assert _sample("http_requests_total", labels) == before + 1


def test_ac_fnd_14_configure_telemetry_is_idempotent() -> None:
    first = configure_telemetry(_settings(), "svc")
    assert configure_telemetry(_settings(), "svc") is first
    assert trace.get_tracer_provider() is first


def test_nfr_pii_04_libraries_that_log_content_are_quiet() -> None:
    configure_logging("DEBUG")
    try:
        # Found by the end-to-end leak search: the chat message, and the uploaded file's name.
        for name in (
            "nemoguardrails.colang.v1_0.runtime.runtime",
            "docling.document_converter",
            "docling.backend.md_backend",
            "presidio-analyzer",
        ):
            assert not logging.getLogger(name).isEnabledFor(logging.INFO), name
        assert logging.getLogger("app.main").isEnabledFor(logging.DEBUG)
    finally:
        configure_logging("INFO")
