"""AC-FND-04 against real Postgres. Needs the stack up; run with `-m integration`."""

import asyncio
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import text

from alembic import command
from app.core.config import load_settings
from app.core.db import create_engine

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
HEAD = "0008_security_events"


def _versions() -> list[str]:
    async def read() -> list[str]:
        engine = create_engine(load_settings())
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(text("SELECT version_num FROM alembic_version"))
                return [r[0] for r in rows]
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_ac_fnd_04_upgrade_head_then_downgrade_base() -> None:
    cfg = Config(str(BACKEND / "alembic.ini"))
    command.upgrade(cfg, "head")
    assert _versions() == [HEAD]
    command.downgrade(cfg, "base")
    assert _versions() == []
    command.upgrade(cfg, "head")
    assert _versions() == [HEAD]
    command.downgrade(cfg, "base")
