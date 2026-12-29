"""AC-AUTH-13 / NFR-AUTH-02: JWT_SECRET required, at least 32 bytes; auth settings defaults."""

import os

import pytest

from app.core.config import REQUIRED_ENV, ConfigError, Settings, load_settings

BASE = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@localhost:5432/db",
    "REDIS_URL": "redis://localhost:6379/0",
    "QDRANT_URL": "http://localhost:6333",
    "NEO4J_URL": "bolt://localhost:7687",
    "NEO4J_USER": "neo4j",
    "NEO4J_PASSWORD": "test-only",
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


def test_ac_auth_13_jwt_secret_required() -> None:
    assert "JWT_SECRET" in REQUIRED_ENV


def test_ac_auth_13_missing_jwt_secret_named(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, BASE)
    with pytest.raises(ConfigError, match="JWT_SECRET"):
        load_settings()


def test_ac_auth_13_short_jwt_secret_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**BASE, "JWT_SECRET": "x" * 31})
    with pytest.raises(ConfigError, match="JWT_SECRET"):
        load_settings()


def test_ac_auth_13_multibyte_secret_counts_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    # 16 characters, 32 bytes in UTF-8: accepted because the rule is bytes.
    _set_env(monkeypatch, {**BASE, "JWT_SECRET": "é" * 16})
    assert load_settings().jwt_secret.get_secret_value() == "é" * 16


def test_ac_auth_13_auth_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**BASE, "JWT_SECRET": "x" * 32})
    s = load_settings()
    assert (s.access_token_minutes, s.refresh_token_days) == (15, 7)
    assert (s.auth_lockout_threshold, s.auth_lockout_minutes) == (5, 15)
    assert (s.rate_limit_per_minute, s.login_rate_limit_per_minute) == (20, 10)
    assert s.admin_email is None and s.admin_password is None
    assert str(s.default_tenant_id) == "00000000-0000-0000-0000-000000000001"


def test_ac_auth_13_blank_admin_env_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(
        monkeypatch, {**BASE, "JWT_SECRET": "x" * 32, "ADMIN_EMAIL": " ", "ADMIN_PASSWORD": ""}
    )
    s = load_settings()
    assert s.admin_email is None and s.admin_password is None


def test_ac_auth_13_jwt_secret_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**BASE, "JWT_SECRET": "s3cret" * 6})
    assert "s3cret" not in repr(load_settings())


def test_ac_auth_13_invalid_admin_email_named(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        **BASE,
        "JWT_SECRET": "x" * 32,
        "ADMIN_EMAIL": "not-an-email",
        "ADMIN_PASSWORD": "p" * 12,
    }
    _set_env(monkeypatch, env)
    with pytest.raises(ConfigError, match="ADMIN_EMAIL"):
        load_settings()


@pytest.mark.parametrize("only", ["ADMIN_EMAIL", "ADMIN_PASSWORD"])
def test_ac_auth_13_half_admin_pair_rejected(monkeypatch: pytest.MonkeyPatch, only: str) -> None:
    value = "admin@example.com" if only == "ADMIN_EMAIL" else "p" * 12
    _set_env(monkeypatch, {**BASE, "JWT_SECRET": "x" * 32, only: value})
    with pytest.raises(ConfigError, match="ADMIN_EMAIL and ADMIN_PASSWORD"):
        load_settings()
