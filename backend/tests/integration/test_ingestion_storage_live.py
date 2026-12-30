"""FR-ING-02 / NFR-ING-02 against real MinIO: round trip under the tenant layout, delete,
and streaming upload/download of a large object with bounded memory."""

import asyncio
import io
import tracemalloc
import uuid

import pytest

from app.core.config import load_settings
from app.core.encryption import MAGIC, FileCipher
from app.modules.ingestion.storage import (
    EncryptingObjectStore,
    ObjectNotFoundError,
    S3ObjectStore,
    original_key,
    parsed_key,
)

pytestmark = pytest.mark.integration

MIB = 1024 * 1024


class _Zeros(io.RawIOBase):
    """Readable stream of `size` bytes produced on demand (never held in memory)."""

    def __init__(self, size: int) -> None:
        self._left = size

    def readable(self) -> bool:
        return True

    def readinto(self, buf: memoryview) -> int:  # type: ignore[override]
        n = min(len(buf), self._left)
        buf[:n] = b"\0" * n
        self._left -= n
        return n


def test_fr_ing_02_round_trip_and_delete() -> None:
    store = S3ObjectStore.from_settings(load_settings())
    tenant, doc = uuid.uuid4(), uuid.uuid4()
    key = parsed_key(tenant, doc, 1)

    async def go() -> None:
        await store.put_bytes(key, b'{"pages": []}', "application/json")
        assert await store.get_bytes(key) == b'{"pages": []}'
        await store.delete(key)
        assert not await store.exists(key)
        with pytest.raises(ObjectNotFoundError):
            await store.get_bytes(key)

    asyncio.run(go())


def test_nfr_ing_02_large_object_streams_with_bounded_memory() -> None:
    size = 128 * MIB
    store = S3ObjectStore.from_settings(load_settings())
    key = original_key(uuid.uuid4(), uuid.uuid4(), 1)

    async def go() -> int:
        await store.put_stream(key, io.BufferedReader(_Zeros(size)), "application/pdf")
        total = 0
        async for chunk in await store.open_stream(key):
            total += len(chunk)
        await store.delete(key)
        return total

    tracemalloc.start()
    try:
        total = asyncio.run(go())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert total == size
    # Measured ~33 MiB for both 48 and 128 MiB objects: bounded by multipart parts and
    # s3transfer queues, not by object size.
    assert peak < 48 * MIB, f"peak {peak / MIB:.1f} MiB"


def test_ac_pii_21_encrypted_round_trip_on_minio() -> None:
    plain = S3ObjectStore.from_settings(load_settings())
    store = EncryptingObjectStore(plain, FileCipher([bytes(32)]))
    key = original_key(uuid.uuid4(), uuid.uuid4(), 1)
    data = bytes(range(256)) * 80_000  # 20 MB, so the upload has several parts

    async def go() -> None:
        try:
            await plain.put_bytes(key, data, "application/pdf")
            assert await store.get_bytes(key) == data  # stored before encryption
            assert await store.encrypt_stored(key)
            assert not await store.encrypt_stored(key)
            assert (await plain.get_bytes(key)).startswith(MAGIC)
            assert data[:64] not in await plain.get_bytes(key)
            assert await store.get_bytes(key) == data
        finally:
            await plain.delete(key)

    asyncio.run(go())


def test_nfr_pii_06_encryption_adds_little_memory() -> None:
    size = 50 * MIB
    plain = S3ObjectStore.from_settings(load_settings())
    sealed = EncryptingObjectStore(plain, FileCipher([bytes(32)]))
    key = original_key(uuid.uuid4(), uuid.uuid4(), 1)

    async def go(store: S3ObjectStore | EncryptingObjectStore) -> int:
        total = 0
        try:
            await store.put_stream(key, io.BufferedReader(_Zeros(size)), "application/pdf")
            async for chunk in await store.open_stream(key):
                total += len(chunk)
        finally:
            await store.delete(key)
        return total

    peaks = []
    for store in (plain, sealed):
        tracemalloc.start()
        try:
            assert asyncio.run(go(store)) == size
            peaks.append(tracemalloc.get_traced_memory()[1] / MIB)
        finally:
            tracemalloc.stop()
    print(f"peak MiB plain {peaks[0]:.1f} encrypted {peaks[1]:.1f}")
    assert peaks[1] - peaks[0] < 16
