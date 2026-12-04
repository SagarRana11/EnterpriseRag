"""Langfuse tracing wrapper (FR-FND-06). Spans carry names only, never inputs or outputs
(conventions: Security, no document content in telemetry)."""

import functools
import inspect
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Protocol, TypeVar, cast

from app.core.config import Settings

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])


class TraceClient(Protocol):
    def start_as_current_observation(self, *, name: str) -> AbstractContextManager[object]: ...

    def flush(self) -> None: ...

    def shutdown(self) -> None: ...


ClientFactory = Callable[[Settings], TraceClient]

_client: TraceClient | None = None


def _langfuse_client(settings: Settings) -> TraceClient:
    from langfuse import Langfuse

    from app.core.telemetry import tracer_provider

    assert settings.langfuse_secret_key is not None  # noqa: S101  # guarded by configure_tracing
    client = Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        host=settings.langfuse_host,
        environment=settings.app_env,
        # Share core's provider; Langfuse's default filter exports only LLM spans (TD-0012).
        tracer_provider=tracer_provider(),
    )
    return cast(TraceClient, client)


def configure_tracing(settings: Settings, factory: ClientFactory = _langfuse_client) -> bool:
    """Enable tracing when both Langfuse keys are set; returns whether it is enabled."""
    global _client
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        _client = None
        logger.info("Langfuse keys not set; tracing disabled")
        return False
    _client = factory(settings)
    logger.info("Langfuse tracing enabled")
    return True


def shutdown_tracing() -> None:
    global _client
    if _client is not None:
        _client.shutdown()
        _client = None


def traced(name: str | None = None) -> Callable[[F], F]:
    """Wrap a sync or async function in a span; a no-op while tracing is disabled."""

    def decorate(fn: F) -> F:
        span_name = name or fn.__qualname__
        if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
            # The span would close before iteration and miss the work.
            raise TypeError(f"@traced does not support generator functions: {span_name}")

        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                client = _client
                if client is None:
                    return await fn(*args, **kwargs)
                with client.start_as_current_observation(name=span_name):
                    return await fn(*args, **kwargs)

            return cast(F, async_wrapper)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            client = _client
            if client is None:
                return fn(*args, **kwargs)
            with client.start_as_current_observation(name=span_name):
                return fn(*args, **kwargs)

        return cast(F, wrapper)

    return decorate
