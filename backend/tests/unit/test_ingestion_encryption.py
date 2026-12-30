"""FR-PII-30, AC-PII-21: the encrypting store, and encrypting what was stored before."""

import base64
import io
import uuid
from datetime import UTC, datetime

import pytest

from app.core.encryption import MAGIC, FileCipher
from app.modules.ingestion.jobs import encrypt_stored_originals
from app.modules.ingestion.models import DocumentVersion, VersionStatus
from app.modules.ingestion.storage import (
    EncryptingObjectStore,
    ObjectNotFoundError,
    original_key,
    parsed_key,
    review_key,
)
from tests.unit.auth_fakes import sync
from tests.unit.ingestion_fakes import FakeObjectStore, FakePipelineRepo
from tests.unit.settings_fakes import make_settings

KEY = bytes(range(32))
T, D = uuid.uuid4(), uuid.uuid4()
ORIGINAL, REVIEW, PARSED = original_key(T, D, 1), review_key(T, D, 1), parsed_key(T, D, 1)


def _store(keys: list[bytes] | None = None) -> tuple[EncryptingObjectStore, FakeObjectStore]:
    inner = FakeObjectStore()
    return EncryptingObjectStore(inner, FileCipher([KEY] if keys is None else keys)), inner


@sync
async def test_ac_pii_21_originals_and_review_copies_are_unreadable_in_the_bucket() -> None:
    store, inner = _store()
    await store.put_stream(ORIGINAL, io.BytesIO(b"PAN ABCPE1234F"), "application/pdf")
    await store.put_bytes(REVIEW, b"Priya Sharma", "application/octet-stream")
    await store.put_bytes(PARSED, b"<PERSON>", "application/json")
    assert inner.objects[ORIGINAL][0].startswith(MAGIC)
    assert b"ABCPE1234F" not in inner.objects[ORIGINAL][0]
    assert b"Priya" not in inner.objects[REVIEW][0]
    assert inner.objects[PARSED][0] == b"<PERSON>"
    assert await store.get_bytes(ORIGINAL) == b"PAN ABCPE1234F"
    assert b"".join([c async for c in await store.open_stream(ORIGINAL, 3)]) == b"PAN ABCPE1234F"
    assert await store.get_bytes(REVIEW) == b"Priya Sharma"
    assert await store.get_bytes(PARSED) == b"<PERSON>"


@sync
async def test_ac_pii_21_store_contract_holds() -> None:
    store, _ = _store()
    with pytest.raises(ObjectNotFoundError):
        await store.get_bytes(ORIGINAL)
    with pytest.raises(ObjectNotFoundError):
        await store.open_stream(ORIGINAL)  # before the response starts
    await store.put_bytes(ORIGINAL, b"", "text/plain")
    assert await store.exists(ORIGINAL) and await store.get_bytes(ORIGINAL) == b""
    await store.delete(ORIGINAL)
    await store.delete(ORIGINAL)
    assert not await store.exists(ORIGINAL)


@sync
async def test_fr_pii_30_without_a_key_files_are_stored_as_today_but_never_a_review_copy() -> None:
    store, inner = _store([])
    await store.put_bytes(ORIGINAL, b"plain", "text/plain")
    assert inner.objects[ORIGINAL][0] == b"plain"
    with pytest.raises(RuntimeError, match="PII_DATA_KEYS"):
        await store.put_bytes(REVIEW, b"Priya Sharma", "text/plain")
    assert REVIEW not in inner.objects


def _version(number: int, status: VersionStatus, reason: str | None = None) -> DocumentVersion:
    return DocumentVersion(
        id=uuid.UUID(int=number),
        tenant_id=T,
        document_id=D,
        version=number,
        object_key=original_key(T, D, number),
        status=status,
        quarantine_reason=reason,
        updated_at=datetime.now(UTC),
    )


@sync
async def test_ac_pii_21_the_job_can_stop_and_run_again() -> None:
    store, inner = _store()
    repo = FakePipelineRepo()
    versions = [_version(n, VersionStatus.READY) for n in range(1, 251)]
    versions.append(_version(251, VersionStatus.REJECTED))  # malware: its file is being deleted
    versions.append(_version(252, VersionStatus.REJECTED, reason="rule"))
    versions.append(_version(253, VersionStatus.READY))  # file is missing
    for v in versions:
        repo.versions_by_id[v.id] = v
        if v.version != 253:
            inner.objects[v.object_key] = (f"text {v.version}".encode(), "text/plain")

    real, calls = inner.put_stream, 0

    async def stops(key: str, stream: io.BytesIO, content_type: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 120:
            raise KeyboardInterrupt
        await real(key, stream, content_type)

    inner.put_stream = stops  # type: ignore[assignment,method-assign]
    with pytest.raises(KeyboardInterrupt):
        await encrypt_stored_originals(repo, store)
    inner.put_stream = real  # type: ignore[method-assign]
    assert await encrypt_stored_originals(repo, store) == {
        "encrypted": 132,
        "skipped": 121,
        "failed": 0,
    }
    assert (await encrypt_stored_originals(repo, store))["encrypted"] == 0
    for v in versions:
        if v.version not in (251, 253):
            assert inner.objects[v.object_key][0].startswith(MAGIC)
            assert await store.get_bytes(v.object_key) == f"text {v.version}".encode()
    assert inner.objects[original_key(T, D, 251)][0] == b"text 251"


@sync
async def test_ac_pii_21_one_failing_file_does_not_stop_the_others() -> None:
    store, inner = _store()
    repo = FakePipelineRepo()
    for n in (1, 2, 3):
        v = _version(n, VersionStatus.READY)
        repo.versions_by_id[v.id] = v
        inner.objects[v.object_key] = (b"x", "text/plain")
    real = inner.put_stream

    async def fails(key: str, stream: io.BytesIO, content_type: str) -> None:
        if "/v2/" in key:
            raise OSError("down")
        await real(key, stream, content_type)

    inner.put_stream = fails  # type: ignore[assignment,method-assign]
    assert await encrypt_stored_originals(repo, store) == {
        "encrypted": 2,
        "skipped": 0,
        "failed": 1,
    }
    assert await store.get_bytes(original_key(T, D, 2)) == b"x"  # still whole


def test_ac_pii_22_the_review_needs_a_key() -> None:
    key = base64.b64encode(KEY).decode()
    assert make_settings(pii_review_enabled=True, pii_data_keys=key).pii_review_enabled
    assert make_settings(pii_data_keys=" ").pii_data_keys is None
    with pytest.raises(ValueError, match="PII_DATA_KEYS is required when PII_REVIEW_ENABLED"):
        make_settings(pii_review_enabled=True)
    with pytest.raises(ValueError, match="PII_DATA_KEYS must hold") as failed:
        make_settings(pii_data_keys="c2VjcmV0LXZhbHVl")
    assert "c2VjcmV0LXZhbHVl" not in str(failed.value)
