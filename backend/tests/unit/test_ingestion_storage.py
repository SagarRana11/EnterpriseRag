"""FR-ING-02 / NFR-ING-02: tenant key layout, S3 adapter calls (mocked client), fake contract."""

import asyncio
import io
import uuid
from typing import Any

import pytest
from botocore.exceptions import ClientError  # type: ignore[import-untyped]

from app.modules.ingestion.storage import (
    _TRANSFER,
    ObjectNotFoundError,
    ObjectStore,
    S3ObjectStore,
    original_key,
    parsed_key,
)
from tests.unit.ingestion_fakes import FakeObjectStore

T = uuid.UUID("00000000-0000-0000-0000-000000000001")
D = uuid.UUID("11111111-1111-1111-1111-111111111111")


def test_fr_ing_02_key_layout() -> None:
    base = f"tenants/{T}/documents/{D}/v3"
    assert original_key(T, D, 3) == f"{base}/original"
    assert parsed_key(T, D, 3) == f"{base}/parsed.json"


def test_fr_ing_02_version_must_be_positive() -> None:
    with pytest.raises(ValueError, match="version"):
        original_key(T, D, 0)


class _Body:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        self.closed = True


def _not_found(op: str) -> ClientError:
    return ClientError({"Error": {"Code": "NoSuchKey"}}, op)


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.data: dict[str, bytes] = {}

    def upload_fileobj(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("upload_fileobj", args, kwargs))

    def put_object(self, **kwargs: Any) -> None:
        self.calls.append(("put_object", (), kwargs))
        self.data[kwargs["Key"]] = kwargs["Body"]

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        if Key not in self.data:
            raise _not_found("GetObject")
        return {"Body": _Body(self.data[Key])}

    def delete_object(self, **kwargs: Any) -> None:
        self.calls.append(("delete_object", (), kwargs))

    def head_object(self, Bucket: str, Key: str) -> None:  # noqa: N803
        if Key not in self.data:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")


def test_nfr_ing_02_put_stream_hands_stream_to_multipart_upload() -> None:
    client = _Client()
    stream = io.BytesIO(b"x" * 10)
    asyncio.run(S3ObjectStore(client, "documents").put_stream("k", stream, "application/pdf"))
    name, args, kwargs = client.calls[0]
    # The stream object itself goes to boto3 (no read into memory here); bounded transfer.
    assert (name, args) == ("upload_fileobj", (stream, "documents", "k"))
    assert stream.tell() == 0
    assert kwargs == {"ExtraArgs": {"ContentType": "application/pdf"}, "Config": _TRANSFER}
    parts = max(_TRANSFER.max_concurrency, _TRANSFER.max_in_memory_upload_chunks)
    assert _TRANSFER.multipart_chunksize * parts <= 16 * 1024 * 1024


def test_fr_ing_02_s3_round_trip_and_missing_key() -> None:
    store = S3ObjectStore(_Client(), "documents")

    async def go() -> None:
        await store.put_bytes("k", b"abcdef", "application/json")
        assert await store.get_bytes("k") == b"abcdef"
        assert [c async for c in await store.open_stream("k", chunk_size=4)] == [b"abcd", b"ef"]
        assert await store.exists("k") is True
        assert await store.exists("nope") is False
        with pytest.raises(ObjectNotFoundError):
            await store.get_bytes("nope")
        # Missing key fails when opening, before any chunk is consumed.
        with pytest.raises(ObjectNotFoundError):
            await store.open_stream("nope")

    asyncio.run(go())


def test_fr_ing_02_stream_body_closed_on_early_exit() -> None:
    client = _Client()
    client.data["k"] = b"abcdef"
    bodies: list[_Body] = []
    real_get = client.get_object

    def get_object(Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        resp = real_get(Bucket, Key)
        bodies.append(resp["Body"])
        return resp

    client.get_object = get_object  # type: ignore[method-assign]
    store = S3ObjectStore(client, "b")

    async def go() -> None:
        stream = await store.open_stream("k", chunk_size=2)
        assert await anext(stream) == b"ab"
        await stream.aclose()  # type: ignore[attr-defined]

    asyncio.run(go())
    assert bodies[0].closed


def test_fr_ing_02_other_client_errors_propagate() -> None:
    client = _Client()

    def boom(**_: Any) -> None:
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "HeadObject")

    client.head_object = boom  # type: ignore[method-assign,assignment]
    with pytest.raises(ClientError):
        asyncio.run(S3ObjectStore(client, "b").exists("k"))


@pytest.mark.parametrize("make", [lambda: S3ObjectStore(_Client(), "b"), FakeObjectStore])
def test_fr_ing_02_implementations_satisfy_protocol(make: Any) -> None:
    store: ObjectStore = make()

    async def go() -> None:
        await store.put_bytes("a", b"1", "text/plain")
        await store.delete("a")
        await store.delete("a")  # idempotent

    asyncio.run(go())


def test_fr_ing_02_fake_round_trip() -> None:
    store = FakeObjectStore()

    async def go() -> None:
        await store.put_stream("k", io.BytesIO(b"hello"), "text/plain")
        assert [c async for c in await store.open_stream("k", chunk_size=2)] == [b"he", b"ll", b"o"]
        await store.delete("k")
        assert not await store.exists("k")

    asyncio.run(go())
