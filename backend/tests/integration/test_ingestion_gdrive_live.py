"""AC-ING-10, D-0056 against real Postgres (migration 0004, SQL GdriveRepository), MinIO and
Redis (one-time OAuth state). Google is faked: no network to Drive."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.fernet import Fernet
from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import load_settings
from app.core.db import create_engine
from app.modules.ingestion import connectors
from app.modules.ingestion.api import RedisStateStore
from app.modules.ingestion.gdrive import TokenCipher
from app.modules.ingestion.models import ConnectionStatus, GdriveConnection, GdriveFolder
from app.modules.ingestion.repository import SqlIngestionRepository
from app.modules.ingestion.storage import S3ObjectStore
from tests.integration.test_auth_schema_live import CFG
from tests.unit.ingestion_fakes import FakeDrive, FakeEnqueuer, drive_file

pytestmark = pytest.mark.integration

ROOT = "liveRoot1"


@pytest.fixture
def migrated() -> Iterator[None]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    yield
    command.downgrade(CFG, "base")


async def _seed(engine: Any, cipher: TokenCipher, tenant: uuid.UUID) -> None:
    async with AsyncSession(engine) as s:
        c = GdriveConnection(
            id=uuid.uuid4(),
            tenant_id=tenant,
            encrypted_refresh_token=cipher.encrypt("tok"),
            account_email="a@drive.example",
            created_by=tenant,
        )
        s.add(c)
        await s.flush()
        s.add(
            GdriveFolder(
                id=uuid.uuid4(), tenant_id=tenant, connection_id=c.id, folder_id=ROOT, name="R"
            )
        )
        await s.commit()


async def _sync(engine: Any, deps: dict[str, Any], tenant: uuid.UUID) -> Any:
    async with AsyncSession(engine, expire_on_commit=False) as s:
        repo = SqlIngestionRepository(s)
        return await connectors.sync_tenant(connectors.SyncDeps(repo=repo, **deps), tenant)


def test_ac_ing_10_live_sync_versions_and_revocation(migrated: None) -> None:
    async def run() -> None:
        settings = load_settings()
        engine = create_engine(settings)
        store = S3ObjectStore.from_settings(settings)
        cipher = TokenCipher(Fernet.generate_key().decode())
        drive, queue = FakeDrive(), FakeEnqueuer()
        drive.folder_node(ROOT)
        drive.put(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
        deps = {
            "store": store,
            "enqueuer": queue,
            "cipher": cipher,
            "drive_factory": lambda _t: drive,
            "max_bytes": settings.ingest_max_bytes,
        }
        tenant = uuid.uuid4()
        try:
            await _seed(engine, cipher, tenant)
            first = await _sync(engine, deps, tenant)
            again = await _sync(engine, deps, tenant)
            drive.put(ROOT, drive_file("f1", "a.txt", b"alpha v2"), b"alpha v2")
            changed = await _sync(engine, deps, tenant)
            assert (first.created, again.unchanged, changed.updated) == (1, 1, 1)

            async with AsyncSession(engine) as s:
                repo = SqlIngestionRepository(s)
                doc = await repo.drive_document_for_update(tenant, "f1")
                assert doc is not None
                versions = await repo.versions(tenant, [doc.id])
                assert [v.version for v in versions] == [1, 2]
                assert versions[1].source_revision == drive_file("f1", "a", b"alpha v2").md5
                assert await store.get_bytes(versions[1].object_key) == b"alpha v2"
                keys = [v.object_key for v in versions]
                future = datetime.now(UTC) + timedelta(minutes=1)
                assert await repo.tenants_due_for_sync(future) == [tenant]
                await s.rollback()

            drive.revoked = True
            await _sync(engine, deps, tenant)
            async with AsyncSession(engine) as s:
                repo = SqlIngestionRepository(s)
                conn = await repo.connection(tenant)
                assert conn is not None and conn.status == ConnectionStatus.REVOKED.value
                assert await repo.tenants_due_for_sync(future) == []
                assert await repo.delete_connection(tenant) is True
                await repo.commit()
                assert await repo.folders(tenant) == []  # cascade
                assert await repo.drive_document_for_update(tenant, "f1") is not None  # BR-ING-04
            for key in keys:
                await store.delete(key)
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_d_0056_redis_oauth_state_is_single_use() -> None:
    async def run() -> None:
        redis = Redis.from_url(load_settings().redis_url)
        fake_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=redis)))
        states = RedisStateStore(cast(Request, fake_request))
        key = f"gdrive-oauth:test-{uuid.uuid4()}"
        try:
            await states.put(key, {"tenant_id": "t", "verifier": "v"}, 60)
            assert 0 < await redis.ttl(key) <= 60
            assert await states.pop(key) == {"tenant_id": "t", "verifier": "v"}
            assert await states.pop(key) is None
        finally:
            await redis.aclose()

    asyncio.run(run())
