"""FR-ING-02 / NFR-ING-02 against real MinIO: round trip under the tenant layout, delete,
and streaming upload/download of a large object with bounded memory."""

import asyncio
import io
import tracemalloc
import uuid

import pytest

from app.core.config import load_settings
from app.modules.ingestion.storage import (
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
