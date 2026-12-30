"""Encryption of stored files (FR-PII-30): AES-256-GCM over 1 MiB chunks, so a large file is never
held in memory twice. A file has its own key, derived from the configured key and a random salt.
Chunk number and an end mark are part of each nonce, and the storage path is authenticated:
chunks cannot be dropped, reordered or cut off, and a file cannot stand in for another."""

import base64
import binascii
import hashlib
import io
import os
import struct
from collections.abc import AsyncIterator, Sequence
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"RAGENC1\0"
CHUNK = 1024 * 1024
_KEY_ID = 8
_SALT = 32
_TAG = 16
HEADER = len(MAGIC) + _KEY_ID + _SALT


class DecryptionError(Exception):
    """The message is safe to log: never content or key material."""


class FileCipher:
    """The first key encrypts, every key decrypts, so a key can be replaced step by step."""

    def __init__(self, keys: Sequence[bytes]) -> None:
        if any(len(k) != 32 for k in keys):
            raise ValueError("each key must be 32 bytes")
        self._keys = {hashlib.sha256(k).digest()[:_KEY_ID]: k for k in keys}
        self._current = next(iter(self._keys), None)

    @classmethod
    def parse(cls, value: str | None) -> "FileCipher":
        """Comma-separated base64 keys, as in PII_DATA_KEYS."""
        parts = [p.strip() for p in (value or "").split(",") if p.strip()]
        try:
            return cls([base64.b64decode(p, altchars=b"-_", validate=True) for p in parts])
        except binascii.Error:
            raise ValueError("each key must be base64") from None

    @property
    def enabled(self) -> bool:
        return self._current is not None

    def _chunk_cipher(self, key_id: bytes, salt: bytes) -> AESGCM:
        key = self._keys.get(key_id)
        if key is None:
            raise DecryptionError("the file was encrypted with a key that is not configured")
        return AESGCM(HKDF(SHA256(), 32, salt, b"rag-file").derive(key))

    def encrypting(self, source: BinaryIO, path: str) -> "EncryptingReader":
        if self._current is None:
            raise RuntimeError("no encryption key is configured")
        salt = os.urandom(_SALT)
        header = MAGIC + self._current + salt
        return EncryptingReader(source, header, self._chunk_cipher(self._current, salt), path)

    async def decrypting(self, chunks: AsyncIterator[bytes], path: str) -> AsyncIterator[bytes]:
        """Yields the content. A file without the header was stored before encryption and passes
        through unchanged."""
        buffer = bytearray()
        async for data in chunks:
            buffer += data
            if len(buffer) >= HEADER:
                break
        if not is_encrypted(buffer):
            if buffer:
                yield bytes(buffer)
            async for data in chunks:
                yield data
            return
        if len(buffer) < HEADER:
            raise DecryptionError("the encrypted file is cut off")
        key_id = bytes(buffer[len(MAGIC) : len(MAGIC) + _KEY_ID])
        aead = self._chunk_cipher(key_id, bytes(buffer[HEADER - _SALT : HEADER]))
        del buffer[:HEADER]
        size, number = CHUNK + _TAG, 0
        async for data in chunks:
            buffer += data
            # The last chunk carries the end mark, so one full chunk stays back until the end.
            while len(buffer) > size:
                yield _open(aead, bytes(buffer[:size]), number, False, path)
                del buffer[:size]
                number += 1
        while len(buffer) > size:
            yield _open(aead, bytes(buffer[:size]), number, False, path)
            del buffer[:size]
            number += 1
        last = _open(aead, bytes(buffer), number, True, path)
        if last:
            yield last


def is_encrypted(start: bytes | bytearray) -> bool:
    return bytes(start[: len(MAGIC)]) == MAGIC


def _nonce(number: int, last: bool) -> bytes:
    return bytes(3) + struct.pack(">Q?", number, last)


def _open(aead: AESGCM, data: bytes, number: int, last: bool, path: str) -> bytes:
    try:
        return aead.decrypt(_nonce(number, last), data, path.encode())
    except InvalidTag:
        raise DecryptionError("the encrypted file is damaged or was moved") from None


class EncryptingReader(io.RawIOBase):
    """Readable stream of the encrypted file; reads the source one chunk ahead."""

    def __init__(self, source: BinaryIO, header: bytes, aead: AESGCM, path: str) -> None:
        self._source, self._aead, self._path = source, aead, path
        self._out = memoryview(header)
        self._next = _read_chunk(source)
        self._number = 0
        self._done = False

    def readable(self) -> bool:
        return True

    def readinto(self, target: memoryview) -> int:  # type: ignore[override]
        if not self._out and not self._done:
            data, self._next = self._next, _read_chunk(self._source) if self._next else b""
            self._done = not self._next
            nonce = _nonce(self._number, self._done)
            self._out = memoryview(self._aead.encrypt(nonce, data, self._path.encode()))
            self._number += 1
        n = min(len(target), len(self._out))
        target[:n] = self._out[:n]
        self._out = self._out[n:]
        return n


def _read_chunk(source: BinaryIO) -> bytes:
    """A whole chunk unless the source ends: a short read must not end the file early."""
    parts: list[bytes] = []
    missing = CHUNK
    while missing and (data := source.read(missing)):
        parts.append(data)
        missing -= len(data)
    return b"".join(parts)


async def collect(chunks: AsyncIterator[bytes]) -> bytes:
    out = io.BytesIO()
    async for c in chunks:
        out.write(c)
    return out.getvalue()
