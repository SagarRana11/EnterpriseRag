"""AC-FND-06: traced functions run unchanged without keys; emit spans with a (fake) client."""

import asyncio
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import pytest
from pydantic import SecretStr

from app.core import tracing
from app.core.config import Settings
from app.core.tracing import configure_tracing, shutdown_tracing, traced


class FakeClient:
    def __init__(self) -> None:
        self.spans: list[str] = []
        self.shut = False

    def start_as_current_observation(
        self, *, name: str, **content: Any
    ) -> AbstractContextManager[object]:
        @contextmanager
        def span() -> Iterator[object]:
            self.spans.append(name)
            yield object()

        return span()

    def flush(self) -> None:
        pass

    def shutdown(self) -> None:
        self.shut = True


def _settings(public: str | None = None, secret: str | None = None) -> Settings:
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
        langfuse_public_key=public,
        langfuse_secret_key=SecretStr(secret) if secret is not None else None,
    )


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    yield
    tracing._client = None


@traced()
def add(a: int, b: int) -> int:
    return a + b


@traced("custom.name")
async def aecho(x: str) -> str:
    return x


@traced()
def boom() -> None:
    raise ValueError("bad")


def _fail_factory(settings: Settings) -> FakeClient:
    raise AssertionError("factory must not be called without keys")


@pytest.mark.parametrize(("public", "secret"), [(None, None), ("pk", None), (None, "sk"), ("", "")])
def test_ac_fnd_06_no_keys_is_noop(
    public: str | None, secret: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="app.core.tracing")
    assert configure_tracing(_settings(public, secret), factory=_fail_factory) is False
    assert add(2, 3) == 5
    assert asyncio.run(aecho("hi")) == "hi"
    with pytest.raises(ValueError, match="bad"):
        boom()
    assert [r.message for r in caplog.records] == ["Langfuse keys not set; tracing disabled"]


def test_ac_fnd_06_keys_set_emits_spans() -> None:
    fake = FakeClient()
    assert configure_tracing(_settings("pk", "sk"), factory=lambda s: fake) is True
    assert add(2, 3) == 5
    assert asyncio.run(aecho("hi")) == "hi"
    with pytest.raises(ValueError, match="bad"):
        boom()
    assert fake.spans == [add.__qualname__, "custom.name", boom.__qualname__]


def test_ac_fnd_06_shutdown_disables() -> None:
    fake = FakeClient()
    configure_tracing(_settings("pk", "sk"), factory=lambda s: fake)
    shutdown_tracing()
    assert fake.shut
    add(1, 1)
    assert fake.spans == []


def test_ac_fnd_06_real_factory_builds_langfuse_client(monkeypatch: pytest.MonkeyPatch) -> None:
    from langfuse import Langfuse
    from opentelemetry import trace
    from opentelemetry.util._once import Once

    # Langfuse replaces the global OTel provider (TD-0012); restore it after the test.
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", trace._TRACER_PROVIDER)
    monkeypatch.setattr(trace, "_TRACER_PROVIDER_SET_ONCE", Once())
    configure_tracing(_settings("pk-test", "sk-test"))
    try:
        assert isinstance(tracing._client, Langfuse)
    finally:
        shutdown_tracing()


def test_ac_fnd_06_generators_rejected() -> None:
    def gen() -> Iterator[int]:
        yield 1

    with pytest.raises(TypeError, match="generator"):
        traced()(gen)


def test_ac_fnd_06_enabled_logs_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="app.core.tracing")
    configure_tracing(_settings("pk", "sk"), factory=lambda s: FakeClient())
    assert [r.message for r in caplog.records] == ["Langfuse tracing enabled"]
