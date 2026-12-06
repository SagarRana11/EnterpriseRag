"""In-memory auth repository and helpers for unit tests."""

import asyncio
import functools
import uuid
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

from pydantic import SecretStr

from app.core.config import Settings
from app.modules.auth.models import RefreshToken, Role, User
from app.modules.auth.security import hash_password

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
PASSWORD = "correct horse battery"  # noqa: S105 - test-only
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url="redis://localhost:6379/0",
        qdrant_url="http://localhost:6333",
        neo4j_url="bolt://localhost:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("x"),
        jwt_secret=SecretStr("s" * 32),
    )


def make_user(
    email: str = "user@example.com", *, active: bool = True, role: Role = Role.USER
) -> User:
    return User(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        email=email,
        password_hash=hash_password(PASSWORD),
        role=role,
        is_active=active,
        must_change_password=False,
        failed_logins=0,
    )


class FakeRepo:
    def __init__(self, *users: User) -> None:
        self.users = {u.id: u for u in users}
        self.tokens: dict[str, RefreshToken] = {}
        self.commits = 0

    async def user_by_email_for_update(self, tenant_id: uuid.UUID, email: str) -> User | None:
        return next(
            (u for u in self.users.values() if u.tenant_id == tenant_id and u.email == email),
            None,
        )

    async def user_by_id(self, user_id: uuid.UUID) -> User | None:
        return self.users.get(user_id)

    async def add_refresh_token(self, token: RefreshToken) -> None:
        self.tokens[token.token_hash] = token

    async def refresh_token_for_update(self, token_hash: str) -> RefreshToken | None:
        return self.tokens.get(token_hash)

    async def revoke_user_tokens(self, user_id: uuid.UUID, now: datetime) -> None:
        for t in self.tokens.values():
            if t.user_id == user_id and t.revoked_at is None:
                t.revoked_at = now

    async def commit(self) -> None:
        self.commits += 1


def sync[**P](fn: Callable[P, Coroutine[Any, Any, None]]) -> Callable[P, None]:
    """Run an async test body with asyncio.run (no pytest-asyncio dependency)."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(fn(*args, **kwargs))

    return wrapper
