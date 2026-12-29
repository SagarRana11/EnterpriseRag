"""AC-ING-04 / FR-ING-08 against real ClamAV + MinIO: EICAR rejected and deleted, clean file
passes, and a 30 MB stream (above clamd's 25M default) is accepted (StreamMaxLength)."""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest

from app.core.config import load_settings
from app.modules.ingestion.models import DocumentVersion, VersionStatus
from app.modules.ingestion.scanners import ClamdScanner, scan_version
from app.modules.ingestion.storage import S3ObjectStore, original_key
from tests.unit.ingestion_fakes import FakeIngestionRepo

pytestmark = pytest.mark.integration

# Standard antivirus test string, split so this file is not itself flagged.
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-" + b"STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def _version(key: str) -> DocumentVersion:
    return DocumentVersion(
        id=uuid.uuid4(), document_id=uuid.uuid4(), object_key=key, status=VersionStatus.PENDING
    )


def _run_scan(data: bytes) -> tuple[bool, DocumentVersion, bool]:
    settings = load_settings()
    store = S3ObjectStore.from_settings(settings)
    key = original_key(uuid.uuid4(), uuid.uuid4(), 1)
    version = _version(key)

    async def go() -> tuple[bool, bool]:
        await store.put_bytes(key, data, "text/plain")
        ok = await scan_version(
            FakeIngestionRepo(), store, ClamdScanner.from_settings(settings), version
        )
        exists = await store.exists(key)
        await store.delete(key)
        return ok, exists

    ok, exists = asyncio.run(go())
    return ok, version, exists


def test_ac_ing_04_eicar_rejected_and_deleted() -> None:
    ok, version, exists = _run_scan(EICAR)
    assert ok is False and version.status == VersionStatus.REJECTED and exists is False


def test_fr_ing_08_clean_file_passes() -> None:
    ok, version, exists = _run_scan(b"quarterly report, nothing to see")
    assert ok is True and version.status == VersionStatus.PENDING and exists is True


def test_fr_ing_08_stream_above_clamd_default_limit() -> None:
    size = 30 * 1024 * 1024

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(size // (1024 * 1024)):
            yield b"a" * (1024 * 1024)

    result = asyncio.run(ClamdScanner.from_settings(load_settings()).scan(chunks()))
    assert result.clean
