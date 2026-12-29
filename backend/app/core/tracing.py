"""Langfuse tracing wrapper (FR-FND-06). Spans carry names only, never inputs or outputs
(conventions: Security, no document content in telemetry), unless the dev-only
`LANGFUSE_TRACE_CONTENT` flag is on (FR-TRC-01, D-0094)."""

import functools
import inspect
import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from typing import Any, Protocol, TypeVar, cast

from app.core.config import Settings
from app.core.trace_about import about

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])


class TraceClient(Protocol):
    def start_as_current_observation(
        self, *, name: str, **content: Any
    ) -> AbstractContextManager[object]: ...

    def flush(self) -> None: ...

    def shutdown(self) -> None: ...


ClientFactory = Callable[[Settings], TraceClient]

_client: TraceClient | None = None
_content = False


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
    global _client, _content
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        _client = None
        _content = False
        logger.info("Langfuse keys not set; tracing disabled")
        return False
    _client = factory(settings)
    _content = settings.langfuse_trace_content
    logger.info("Langfuse tracing enabled", extra={"content": str(_content)})
    return True


def shutdown_tracing() -> None:
    global _client, _content
    if _client is not None:
        _client.shutdown()
        _client = None
    _content = False


def content_enabled() -> bool:
    """True when spans may carry document content (FR-TRC-01). Callers build heavy payloads
    only when this is true."""
    return _client is not None and _content


class Step:
    """Handle on the current span; content updates are dropped unless content is enabled."""

    def __init__(self, observation: object | None) -> None:
        self._obs = observation
        self._has_output = False

    def update(self, **content: Any) -> None:
        if self._obs is None or not _content:
            return
        self._has_output = self._has_output or "output" in content
        try:
            self._obs.update(**content)  # type: ignore[attr-defined]
        except Exception as exc:  # FR-TRC-08: tracing never fails the job
            logger.warning("trace_update_failed", extra={"error": type(exc).__name__})

    def record(self, **builders: Callable[[], Any]) -> None:
        """Like `update`, but each value is built lazily, only with content enabled, and a
        builder error is logged and dropped (FR-TRC-08)."""
        if self._obs is None or not _content:
            return
        try:
            content = {k: build() for k, build in builders.items()}
        except Exception as exc:
            logger.warning("trace_payload_failed", extra={"error": type(exc).__name__})
            return
        self.update(**content)

    def unfinished(self, exc: BaseException) -> None:
        """FR-TRC-09: a step that failed or was stopped has no result, so its output says why.
        With content off only the exception's type name is sent (FR-TRC-02)."""
        kind = type(exc).__name__
        if self._obs is not None and not _content and isinstance(exc, Exception):
            try:
                self._obs.update(level="ERROR", status_message=kind)  # type: ignore[attr-defined]
            except Exception as err:  # FR-TRC-08
                logger.warning("trace_update_failed", extra={"error": type(err).__name__})
        if self._has_output:
            if not isinstance(exc, Exception):  # a partial result must not look complete
                self.update(level="WARNING", status_message=f"stopped: {kind}")
            return
        if isinstance(exc, Exception):
            self.record(output=lambda: {"error": f"{kind}: {exc}"})
        else:  # cancelled, or the client left
            self.update(output={"stopped": kind}, level="WARNING")


@contextmanager
def step(name: str, *, session_id: str | None = None, **content: Any) -> Iterator[Step]:
    """A span named `name`; `content` (input, output, metadata, as_type, model) is sent only
    with content enabled (FR-TRC-02). `session_id` starts a trace grouped by Langfuse session
    (FR-TRC-03)."""
    client = _client
    if client is None:
        yield Step(None)
        return
    failure: BaseException | None = None
    with ExitStack() as stack:
        try:
            if session_id is not None:
                from langfuse import propagate_attributes

                stack.enter_context(propagate_attributes(session_id=session_id, trace_name=name))
            kwargs = content if _content else {}
            if _content and (purpose := about(name)):  # FR-TRC-10
                kwargs["metadata"] = {"about": purpose, **(kwargs.get("metadata") or {})}
            obs = stack.enter_context(client.start_as_current_observation(name=name, **kwargs))
        except Exception as exc:  # FR-TRC-08
            logger.warning("trace_start_failed", extra={"error": type(exc).__name__})
            obs = None
        current = Step(obs)
        try:
            yield current
        except BaseException as exc:
            current.unfinished(exc)
            if _content:
                raise
            # The SDK writes the message of an exception that passes through it to the span, and
            # a message can quote user text (e.g. SQL parameters): raise it after the span ends.
            failure = exc
    if failure is not None:
        raise failure


def image(png: bytes | None) -> object:
    """A PNG as a Langfuse media attachment (FR-TRC-04)."""
    if not png:
        return None
    try:
        from langfuse import LangfuseMedia

        return LangfuseMedia(content_bytes=png, content_type="image/png")  # type: ignore[arg-type]
    except Exception:  # FR-TRC-08
        return f"<png {len(png)} bytes>"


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
                with step(span_name):
                    return await fn(*args, **kwargs)

            return cast(F, async_wrapper)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with step(span_name):
                return fn(*args, **kwargs)

        return cast(F, wrapper)

    return decorate
