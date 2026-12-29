"""AC-FND-04: core/db builds an async engine from settings; Alembic is wired to it."""

from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.db import create_engine

BACKEND = Path(__file__).resolve().parents[2]


def _settings(url: str) -> Settings:
    return Settings(
        database_url=url,
        redis_url="redis://x",
        qdrant_url="http://x",
        neo4j_url="bolt://x",
        neo4j_user="u",
        neo4j_password=SecretStr("p"),
        jwt_secret=SecretStr("x" * 32),
        s3_endpoint_url="http://h",
        s3_access_key="a",
        s3_secret_key=SecretStr("x"),
        clamav_host="h",
    )


def test_ac_fnd_04_engine_uses_settings_url() -> None:
    engine = create_engine(_settings("postgresql+asyncpg://u:p@db:5432/rag"))
    assert isinstance(engine, AsyncEngine)
    assert engine.url.drivername == "postgresql+asyncpg"
    assert engine.url.host == "db"
    assert engine.sync_engine.hide_parameters  # FR-TRC-02: errors never quote user text


def test_ac_fnd_04_engine_rejects_sync_driver() -> None:
    with pytest.raises(ValueError, match="async driver"):
        create_engine(_settings("postgresql://u:p@db:5432/rag"))


def test_ac_fnd_04_linear_history_from_baseline() -> None:
    # Linear history: one head, one base, and the base is the empty baseline.
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert script.get_bases() == ["0001_baseline"]
