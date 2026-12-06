from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    url = make_url(settings.database_url)
    if not url.get_dialect().is_async:
        raise ValueError("DATABASE_URL must use an async driver, e.g. postgresql+asyncpg://")
    return create_async_engine(url, pool_pre_ping=True)


class Base(DeclarativeBase):
    """Shared metadata; each module declares its own tables on it (Alembic autogenerate)."""
