"""AC-AUTH-02 / FR-AUTH-02: api start seeds the env Admin only when configured."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import main
from tests.unit.test_auth_settings import BASE, _set_env

ENV = {**BASE, "JWT_SECRET": "s" * 32}


def test_ac_auth_02_seed_called_when_admin_env_set(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**ENV, "ADMIN_EMAIL": "a@example.com", "ADMIN_PASSWORD": "p" * 12})
    seed = AsyncMock(return_value=True)
    monkeypatch.setattr(main, "seed_admin", seed)
    with TestClient(main.app):
        pass
    seed.assert_awaited_once()


def test_ac_auth_02_seed_skipped_without_admin_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, ENV)
    seed = AsyncMock()
    monkeypatch.setattr(main, "seed_admin", seed)
    with TestClient(main.app):
        pass
    seed.assert_not_awaited()
