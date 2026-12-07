"""In-memory ObjectStore for unit tests (plan: one fake per adapter)."""

from collections.abc import AsyncIterator
from typing import BinaryIO

from app.modules.ingestion.storage import CHUNK, ObjectNotFoundError


class FakeObjectStore:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put_stream(self, key: str, stream: BinaryIO, content_type: str) -> None:
        self.objects[key] = (stream.read(), content_type)

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def get_bytes(self, key: str) -> bytes:
        if key not in self.objects:
            raise ObjectNotFoundError(key)
        return self.objects[key][0]

    async def open_stream(self, key: str, chunk_size: int = CHUNK) -> AsyncIterator[bytes]:
        data = await self.get_bytes(key)

        async def chunks() -> AsyncIterator[bytes]:
            for i in range(0, len(data), chunk_size):
                yield data[i : i + chunk_size]

        return chunks()

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def exists(self, key: str) -> bool:
        return key in self.objects
