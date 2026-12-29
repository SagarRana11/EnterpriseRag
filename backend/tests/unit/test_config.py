"""AC-FND-03 (fail-fast config, .env.example complete) and AC-FND-11 (.env ignored, no secrets)."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import REQUIRED_ENV, ConfigError, Settings, load_settings

ROOT = Path(__file__).parents[3]
VALID = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@localhost:5432/db",
    "REDIS_URL": "redis://localhost:6379/0",
    "QDRANT_URL": "http://localhost:6333",
    "NEO4J_URL": "bolt://localhost:7687",
    "NEO4J_USER": "neo4j",
    "NEO4J_PASSWORD": "test-only",
    "JWT_SECRET": "x" * 32,
    "S3_ENDPOINT_URL": "http://localhost:9000",
    "S3_ACCESS_KEY": "minio",
    "S3_SECRET_KEY": "test-only",
    "CLAMAV_HOST": "localhost",
}


def _set_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    fields = {name.upper() for name in Settings.model_fields}
    for key in list(os.environ):
        if key.upper() in fields:
            monkeypatch.delenv(key)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def test_ac_fnd_03_loads_when_required_present(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, VALID)
    settings = load_settings()
    assert settings.redis_url == VALID["REDIS_URL"]


def test_ac_fnd_03_required_set_is_exact() -> None:
    assert REQUIRED_ENV == set(VALID)


@pytest.mark.parametrize("missing", sorted(VALID))
def test_ac_fnd_03_missing_key_is_named(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    _set_env(monkeypatch, {k: v for k, v in VALID.items() if k != missing})
    with pytest.raises(ConfigError, match=missing):
        load_settings()


def test_ac_fnd_03_app_startup_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {k: v for k, v in VALID.items() if k != "DATABASE_URL"})
    from app.main import app

    with pytest.raises(ConfigError, match="DATABASE_URL"), TestClient(app):
        pass


def test_ac_fnd_03_empty_value_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**VALID, "REDIS_URL": ""})
    with pytest.raises(ConfigError, match="REDIS_URL"):
        load_settings()


def test_ac_fnd_03_startup_process_exits_nonzero_naming_key() -> None:
    env = {k: v for k, v in os.environ.items() if k.upper() not in REQUIRED_ENV} | {
        k: v for k, v in VALID.items() if k != "QDRANT_URL"
    }
    script = (
        "from fastapi.testclient import TestClient; from app.main import app; "
        "TestClient(app).__enter__()"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        cwd=Path(__file__).parents[2],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "QDRANT_URL" in result.stderr


def test_ac_fnd_03_env_example_lists_every_field() -> None:
    text = (ROOT / ".env.example").read_text()
    keys = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, re.M))
    compose_only = {
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "POSTGRES_PORT",
        "REDIS_PORT",
        "QDRANT_PORT",
        "NEO4J_HTTP_PORT",
        "NEO4J_BOLT_PORT",
        "API_PORT",
        "FRONTEND_PORT",
        "LANGFUSE_PORT",
        "MINIO_PORT",
        "LANGFUSE_SALT",
        "LANGFUSE_INIT_ORG_ID",
        "LANGFUSE_INIT_ORG_NAME",
        "LANGFUSE_INIT_PROJECT_ID",
        "LANGFUSE_INIT_PROJECT_NAME",
        "LANGFUSE_INIT_PROJECT_PUBLIC_KEY",
        "LANGFUSE_INIT_PROJECT_SECRET_KEY",
        "LANGFUSE_INIT_USER_EMAIL",
        "LANGFUSE_INIT_USER_NAME",
        "LANGFUSE_INIT_USER_PASSWORD",
        "LANGFUSE_ENCRYPTION_KEY",
        "LANGFUSE_NEXTAUTH_SECRET",
        "CLICKHOUSE_PASSWORD",
        "MINIO_ROOT_PASSWORD",
        "COMPOSE_OTEL_EXPORTER_OTLP_ENDPOINT",
        "PROMETHEUS_PORT",
        "GRAFANA_PORT",
        "LOKI_PORT",
        "OTEL_HTTP_PORT",
        "GRAFANA_ADMIN_PASSWORD",
        "BACKUP_DIR",
        "BACKUP_KEEP_DAYS",
    }
    assert keys - compose_only == {name.upper() for name in Settings.model_fields}


def test_ac_fnd_03_env_example_starts_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """A copied `.env.example`, blanks included, has to load."""
    text = (ROOT / ".env.example").read_text()
    lines = re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", text, re.M)
    _set_env(monkeypatch, {k: re.sub(r"\s+#.*$", "", v) for k, v in lines} | VALID)
    assert load_settings().agent_min_chunk_score == 0.4  # D-0167
    assert load_settings().agent_min_chunks == 5  # D-0190
    monkeypatch.delenv("AGENT_MIN_CHUNK_SCORE")
    monkeypatch.delenv("AGENT_MIN_CHUNKS")
    assert load_settings().agent_min_chunk_score == 0.4
    assert load_settings().agent_min_chunks == 5


def test_ac_fnd_11_env_is_git_ignored() -> None:
    result = subprocess.run(  # noqa: S603
        ["git", "-c", "core.excludesFile=/dev/null", "check-ignore", "-q", ".env"],  # noqa: S607
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 0


SECRET_PATTERNS = re.compile(
    r"sk-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}"
)


def test_ac_fnd_11_no_secrets_tracked() -> None:
    files = subprocess.run(  # noqa: S603
        ["git", "ls-files"],  # noqa: S607
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    hits = []
    for name in files:
        path = ROOT / name
        if path.suffix in {".lock"} or not path.is_file():
            continue
        try:
            if SECRET_PATTERNS.search(path.read_text()):
                hits.append(name)
        except UnicodeDecodeError:
            continue
    assert hits == []
