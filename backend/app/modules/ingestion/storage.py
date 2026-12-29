"""Object storage adapter (FR-ING-02, C-ARCH-3). S3 API via boto3, so MinIO now and other
S3-compatible stores later change configuration only."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any, BinaryIO, Protocol

import boto3  # type: ignore[import-untyped]
from boto3.s3.transfer import TransferConfig  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import ClientError  # type: ignore[import-untyped]

from app.core.config import Settings

CHUNK = 1024 * 1024
# NFR-ING-02: multipart upload holds at most 2 parts of 8 MiB per upload, whatever the file
# size. `max_in_memory_upload_chunks` matters for non-seekable streams (default 10 parts).
_TRANSFER = TransferConfig(
    multipart_threshold=8 * CHUNK,
    multipart_chunksize=8 * CHUNK,
    max_concurrency=2,
)
# Not a boto3 constructor argument; s3transfer reads the attribute.
_TRANSFER.max_in_memory_upload_chunks = 2


def _prefix(tenant_id: uuid.UUID, document_id: uuid.UUID, version: int) -> str:
    # UUID types keep path segments safe; FR-ING-02 layout.
    if version < 1:
        raise ValueError("version must be >= 1")
    return f"tenants/{tenant_id}/documents/{document_id}/v{version}"


def original_key(tenant_id: uuid.UUID, document_id: uuid.UUID, version: int) -> str:
    return f"{_prefix(tenant_id, document_id, version)}/original"


def parsed_key(tenant_id: uuid.UUID, document_id: uuid.UUID, version: int) -> str:
    return f"{_prefix(tenant_id, document_id, version)}/parsed.json"


class ObjectNotFoundError(LookupError):
    pass


class ObjectStore(Protocol):
    async def put_stream(self, key: str, stream: BinaryIO, content_type: str) -> None: ...

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get_bytes(self, key: str) -> bytes: ...

    async def open_stream(self, key: str, chunk_size: int = CHUNK) -> AsyncIterator[bytes]:
        """Fetch the object, raising ObjectNotFoundError now, then return a chunk iterator,
        so callers can map a missing key to 404 before a streaming response starts."""
        ...

    async def delete(self, key: str) -> None: ...

    async def exists(self, key: str) -> bool: ...


def _missing(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}


class S3ObjectStore:
    """boto3 is blocking; every call runs in a worker thread."""

    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    @classmethod
    def from_settings(cls, settings: Settings) -> "S3ObjectStore":
        client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
            # MinIO needs path-style addressing; region is required by botocore but unused.
            region_name="us-east-1",
            config=Config(
                s3={"addressing_style": "path"}, retries={"max_attempts": 3, "mode": "standard"}
            ),
        )
        return cls(client, settings.s3_bucket)

    async def put_stream(self, key: str, stream: BinaryIO, content_type: str) -> None:
        await asyncio.to_thread(
            self._client.upload_fileobj,
            stream,
            self._bucket,
            key,
            ExtraArgs={"ContentType": content_type},
            Config=_TRANSFER,
        )

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )

    async def _get(self, key: str) -> Any:
        try:
            return await asyncio.to_thread(self._client.get_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _missing(exc):
                raise ObjectNotFoundError(key) from None
            raise

    async def get_bytes(self, key: str) -> bytes:
        body = (await self._get(key))["Body"]
        try:
            data: bytes = await asyncio.to_thread(body.read)
            return data
        finally:
            body.close()

    async def open_stream(self, key: str, chunk_size: int = CHUNK) -> AsyncIterator[bytes]:
        body = (await self._get(key))["Body"]

        async def chunks() -> AsyncIterator[bytes]:
            try:
                while chunk := await asyncio.to_thread(body.read, chunk_size):
                    yield chunk
            finally:
                body.close()

        return chunks()

    async def delete(self, key: str) -> None:
        # S3 delete is idempotent: a missing key is not an error.
        await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)

    async def exists(self, key: str) -> bool:
        try:
            await asyncio.to_thread(self._client.head_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _missing(exc):
                return False
            raise
        return True
