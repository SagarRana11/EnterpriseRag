"""FR-ING-07 / NFR-ING-04: ingestion settings, upload size cap, secret handling, Drive config."""

import pytest
from cryptography.fernet import Fernet

from app.core.config import REQUIRED_ENV, ConfigError, load_settings
from tests.unit.test_auth_settings import BASE, _set_env

ENV = {**BASE, "JWT_SECRET": "x" * 32}
DRIVE = {
    "GDRIVE_CLIENT_ID": "client",
    "GDRIVE_CLIENT_SECRET": "drive-secret-value",
    "GDRIVE_REDIRECT_URI": "http://localhost:8000/connectors/gdrive/callback",
}


def test_fr_ing_07_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, ENV)
    s = load_settings()
    assert s.ingest_max_bytes == 52_428_800
    assert (s.s3_bucket, s.clamav_port, s.ingest_max_retries) == ("documents", 3310, 3)
    assert s.gdrive_poll_minutes == 30
    assert s.gdrive_enabled is False


def test_fr_ing_07_storage_and_scanner_required() -> None:
    assert {"S3_ENDPOINT_URL", "S3_ACCESS_KEY", "S3_SECRET_KEY", "CLAMAV_HOST"} <= REQUIRED_ENV


@pytest.mark.parametrize(
    "missing", ["S3_ENDPOINT_URL", "S3_ACCESS_KEY", "S3_SECRET_KEY", "CLAMAV_HOST"]
)
def test_fr_ing_07_missing_storage_or_scanner_named(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _set_env(monkeypatch, {k: v for k, v in ENV.items() if k != missing})
    with pytest.raises(ConfigError, match=missing):
        load_settings()


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_fr_ing_07_max_bytes_must_be_positive(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    _set_env(monkeypatch, {**ENV, "INGEST_MAX_BYTES": value})
    with pytest.raises(ConfigError, match="INGEST_MAX_BYTES"):
        load_settings()


def test_nfr_ing_04_secrets_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    key = Fernet.generate_key().decode()
    _set_env(
        monkeypatch, {**ENV, **DRIVE, "S3_SECRET_KEY": "s3-secret-value", "GDRIVE_TOKEN_KEY": key}
    )
    text = repr(load_settings())
    for secret in ("s3-secret-value", "drive-secret-value", key):
        assert secret not in text


def test_fr_ing_07_drive_enabled_with_valid_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**ENV, **DRIVE, "GDRIVE_TOKEN_KEY": Fernet.generate_key().decode()})
    assert load_settings().gdrive_enabled is True


def test_fr_ing_07_drive_requires_token_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**ENV, **DRIVE})
    with pytest.raises(ConfigError, match="GDRIVE_TOKEN_KEY is required"):
        load_settings()


def test_fr_ing_07_drive_rejects_non_fernet_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**ENV, **DRIVE, "GDRIVE_TOKEN_KEY": "not-a-key"})
    with pytest.raises(ConfigError, match="must be a Fernet key"):
        load_settings()


def test_fr_ing_07_drive_partial_config_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**ENV, "GDRIVE_CLIENT_ID": "client"})
    with pytest.raises(ConfigError, match="must be set together"):
        load_settings()


def test_fr_ing_07_blank_drive_values_mean_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    blank = {k: "" for k in [*DRIVE, "GDRIVE_TOKEN_KEY"]}
    _set_env(monkeypatch, {**ENV, **blank})
    assert load_settings().gdrive_enabled is False
