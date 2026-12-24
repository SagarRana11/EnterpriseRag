"""OpenTelemetry tracing (FR-FND-13). One TracerProvider for the process; Langfuse reuses it
instead of installing its own (TD-0012). Spans leave the process only when an OTLP endpoint is
set; otherwise they stay in-process (ADR-0004: no-op when backends are absent)."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, Status, StatusCode, Tracer

from app.core.config import Settings

logger = logging.getLogger(__name__)

_provider: TracerProvider | None = None


def configure_telemetry(
    settings: Settings, service_name: str, processor: SpanProcessor | None = None
) -> TracerProvider:
    """Build the process TracerProvider; `processor` lets tests attach an in-memory exporter."""
    global _provider
    if _provider is not None:
        return _provider  # the global provider can be set only once per process
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: service_name}))
    if processor is not None:
        provider.add_span_processor(processor)
    if settings.otel_exporter_otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/traces"
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        logger.info("OTel span export enabled")
    else:
        logger.info("OTEL_EXPORTER_OTLP_ENDPOINT not set; spans stay in-process")
    # Global so the FastAPI middleware, built before lifespan runs, resolves it via the proxy.
    trace.set_tracer_provider(provider)
    _provider = provider
    return provider


def tracer_provider() -> TracerProvider | None:
    return _provider


@contextmanager
def quiet_span(tracer: Tracer, name: str) -> Iterator[Span]:
    """A span that keeps only the type name of an exception: its message can quote user text
    (NFR-RET-04)."""
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise


def instrument_app(app: FastAPI) -> None:
    # Health and metrics scrapes would flood traces with noise. Patterns are regex-searched
    # against the full URL, so anchor only the end.
    FastAPIInstrumentor.instrument_app(app, excluded_urls="/health$,/metrics$")


def shutdown_telemetry() -> None:
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None
