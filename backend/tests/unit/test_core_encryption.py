"""FR-PII-30, AC-PII-21: encryption of stored files."""

import base64
import io
import os
from collections.abc import AsyncIterator

import pytest

from app.core.encryption import CHUNK, HEADER, DecryptionError, FileCipher, collect
from tests.unit.auth_fakes import sync

OLD, NEW = bytes(range(32)), bytes(range(1, 33))
PATH = "tenants/t/documents/d/v1/original"


async def _pieces(data: bytes, size: int) -> AsyncIterator[bytes]:
    for i in range(0, len(data), size):
        yield data[i : i + size]


def _encrypt(cipher: FileCipher, data: bytes, path: str = PATH) -> bytes:
    return io.BufferedReader(cipher.encrypting(io.BytesIO(data), path)).read()


async def _decrypt(cipher: FileCipher, data: bytes, path: str = PATH, size: int = 65536) -> bytes:
    return await collect(cipher.decrypting(_pieces(data, size), path))


@pytest.mark.parametrize("size", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 2 * CHUNK, 3 * CHUNK + 12345])
@pytest.mark.parametrize("piece", [7919, CHUNK, 5 * CHUNK])
@sync
async def test_ac_pii_21_round_trip(size: int, piece: int) -> None:
    data = os.urandom(size)
    sealed = _encrypt(FileCipher([NEW]), data)
    assert data == b"" or len(data) < 16 or data[:16] not in sealed
    assert await _decrypt(FileCipher([NEW]), sealed, size=piece) == data


@sync
async def test_ac_pii_21_tiny_pieces_and_short_reads() -> None:
    class Short(io.BytesIO):
        def read(self, n: int | None = -1) -> bytes:
            return super().read(min(n or 1, 1000) if n and n > 0 else 1000)

    data = os.urandom(5000)
    cipher = FileCipher([NEW])
    sealed = io.BufferedReader(cipher.encrypting(Short(data), PATH)).read()
    assert await _decrypt(cipher, sealed, size=1) == data


@sync
async def test_ac_pii_21_same_content_never_looks_the_same() -> None:
    cipher = FileCipher([NEW])
    assert _encrypt(cipher, b"same")[HEADER:] != _encrypt(cipher, b"same")[HEADER:]


@sync
async def test_ac_pii_21_an_added_key_encrypts_and_the_old_one_still_decrypts() -> None:
    sealed = _encrypt(FileCipher([OLD]), b"before")
    both = FileCipher([NEW, OLD])
    assert await _decrypt(both, sealed) == b"before"
    fresh = _encrypt(both, b"after")
    assert await _decrypt(FileCipher([NEW]), fresh) == b"after"
    for keys in ([OLD], []):
        with pytest.raises(DecryptionError, match="not configured"):
            await _decrypt(FileCipher(keys), fresh)


@sync
async def test_ac_pii_21_a_file_without_header_passes_through() -> None:
    for data in (b"", b"%PDF-1.7 plain", b"RAG", os.urandom(200_000)):
        assert await _decrypt(FileCipher([NEW]), data) == data
        assert await _decrypt(FileCipher([]), data) == data


@sync
async def test_ac_pii_21_every_change_to_the_file_is_noticed() -> None:
    cipher = FileCipher([NEW])
    sealed = _encrypt(cipher, os.urandom(2 * CHUNK + 100))
    block = CHUNK + 16
    first, second = sealed[HEADER : HEADER + block], sealed[HEADER + block : HEADER + 2 * block]
    broken = {
        "cut at a chunk": sealed[: HEADER + block],
        "cut inside a chunk": sealed[:-1],
        "header only": sealed[:HEADER],
        "header cut": sealed[:20],
        "chunk dropped": sealed[:HEADER] + sealed[HEADER + block :],
        "chunks swapped": sealed[:HEADER] + second + first + sealed[HEADER + 2 * block :],
        "chunk repeated": sealed[: HEADER + block] + first + sealed[HEADER + block :],
        "data added": sealed + b"x",
        "salt changed": sealed[:20] + bytes([sealed[20] ^ 1]) + sealed[21:],
        "byte changed": sealed[:-50] + bytes([sealed[-50] ^ 1]) + sealed[-49:],
    }
    for name, data in broken.items():
        with pytest.raises(DecryptionError):
            await _decrypt(cipher, data)
            pytest.fail(name)
    with pytest.raises(DecryptionError):
        await _decrypt(cipher, sealed, path="tenants/t/documents/OTHER/v1/original")


def test_fr_pii_30_keys_are_read_from_the_setting() -> None:
    a, b = base64.b64encode(OLD).decode(), base64.urlsafe_b64encode(bytes([255] * 32)).decode()
    assert FileCipher.parse(f" {a} , {b},").enabled
    assert not FileCipher.parse("").enabled
    assert not FileCipher.parse(None).enabled
    for bad in ("short", "a" * 43, base64.b64encode(b"x" * 16).decode(), "%%%"):
        with pytest.raises(ValueError, match="each key"):
            FileCipher.parse(bad)
