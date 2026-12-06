"""AC-AUTH-01 / FR-AUTH-01 / BR-AUTH-02: auth tables are tenant-ready and match the spec."""

import importlib.util
from pathlib import Path

from app.core.config import Settings
from app.core.db import Base
from app.modules.auth import models


def test_ac_auth_01_tables_registered_on_shared_metadata() -> None:
    assert {"tenants", "users", "refresh_tokens"} <= set(Base.metadata.tables)


def test_ac_auth_01_users_columns() -> None:
    cols = set(models.User.__table__.columns.keys())
    assert cols == {
        "id",
        "tenant_id",
        "email",
        "password_hash",
        "role",
        "is_active",
        "must_change_password",
        "failed_logins",
        "locked_until",
        "created_at",
        "updated_at",
    }


def test_br_auth_02_every_auth_table_carries_tenant_id() -> None:
    for table in ("users", "refresh_tokens"):
        assert "tenant_id" in Base.metadata.tables[table].columns


def test_ac_auth_01_refresh_tokens_columns() -> None:
    cols = set(models.RefreshToken.__table__.columns.keys())
    assert cols == {
        "id",
        "user_id",
        "tenant_id",
        "token_hash",
        "family_id",
        "expires_at",
        "revoked_at",
        "created_at",
    }


def test_br_auth_02_roles_are_admin_and_user() -> None:
    assert {r.value for r in models.Role} == {"admin", "user"}


def test_ac_auth_01_migration_seed_matches_settings_default() -> None:
    path = Path(__file__).parents[2] / "alembic" / "versions" / "0002_auth.py"
    spec = importlib.util.spec_from_file_location("m0002", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.DEFAULT_TENANT_ID == Settings.model_fields["default_tenant_id"].default
