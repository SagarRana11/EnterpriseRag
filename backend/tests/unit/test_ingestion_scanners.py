"""FR-ING-08 / AC-ING-04 / FR-ING-15: clamd INSTREAM client framing and reply parsing, and the
reject + delete + security event step (fakes; real clamd in integration)."""

import asyncio
import logging
import struct
from collections.abc import AsyncIterator

import pytest

from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.scanners import (
    ClamdScanner,
    ScannerUnavailableError,
    ScanResult,
    parse_reply,
    scan_version,
)
from tests.unit.auth_fakes import sync
from tests.unit.ingestion_fakes import FakeScanner
from tests.unit.test_ingestion_service import Env


def test_fr_ing_08_parse_replies() -> None:
    assert parse_reply(b"stream: OK\0") == ScanResult(True)
    assert parse_reply(b"stream: Eicar-Test-Signature FOUND\0") == ScanResult(
        False, "Eicar-Test-Signature"
    )
    for bad in (b"INSTREAM size limit exceeded. ERROR\0", b"weird: OK\0", b"x FOUND\0"):
        with pytest.raises(ScannerUnavailableError):
            parse_reply(bad)


async def _gen(*parts: bytes) -> AsyncIterator[bytes]:
    for p in parts:
        yield p


@sync
async def test_fr_ing_08_instream_framing_against_fake_clamd() -> None:
    received: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        assert await reader.readexactly(10) == b"zINSTREAM\0"
        body = b""
        while size := struct.unpack("!L", await reader.readexactly(4))[0]:
            body += await reader.readexactly(size)
        received.append(body)
        writer.write(b"stream: OK\0")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        result = await ClamdScanner("127.0.0.1", port).scan(_gen(b"ab", b"x" * 300_000))
    assert result.clean and received == [b"ab" + b"x" * 300_000]


@sync
async def test_fr_ing_08_unreachable_clamd_raises_unavailable() -> None:
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    with pytest.raises(ScannerUnavailableError):
        await ClamdScanner("127.0.0.1", port, timeout_s=2).scan(_gen(b"x"))


@sync
async def test_ac_ing_04_infected_rejected_object_deleted_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    env = Env()
    r = await env.upload(b"X5O EICAR test")
    version = env.repo.versions_by_id[r.version_id]
    with caplog.at_level(logging.WARNING, logger="security"):
        ok = await scan_version(env.repo, env.store, FakeScanner(), version)
    assert ok is False and version.status == VersionStatus.REJECTED
    assert version.error == "Rejected: malware detected"
    assert not await env.store.exists(version.object_key)
    [rec] = [x for x in caplog.records if x.getMessage() == "malware_rejected"]
    assert rec.__dict__["version_id"] == str(version.id)
    assert rec.__dict__["signature"] == "Eicar-Test-Signature"
    assert "EICAR test" not in str(rec.__dict__)  # NFR-ING-04


@sync
async def test_fr_ing_08_clean_file_untouched() -> None:
    env = Env()
    r = await env.upload(b"clean")
    version = env.repo.versions_by_id[r.version_id]
    assert await scan_version(env.repo, env.store, FakeScanner(), version) is True
    assert version.status == VersionStatus.PENDING and await env.store.exists(version.object_key)


@sync
async def test_fr_ing_08_scanner_down_never_skips() -> None:
    env = Env()
    r = await env.upload(b"EICAR")
    version = env.repo.versions_by_id[r.version_id]
    with pytest.raises(ScannerUnavailableError):
        await scan_version(env.repo, env.store, FakeScanner(down=True), version)
    assert version.status == VersionStatus.PENDING and await env.store.exists(version.object_key)


@sync
async def test_fr_ing_15_event_logged_even_if_object_delete_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    env = Env()
    r = await env.upload(b"EICAR")
    version = env.repo.versions_by_id[r.version_id]

    async def broken_delete(key: str) -> None:
        raise ConnectionError("minio down")

    env.store.delete = broken_delete  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING), pytest.raises(ConnectionError):
        await scan_version(env.repo, env.store, FakeScanner(), version)
    names = [x.getMessage() for x in caplog.records]
    assert version.status == VersionStatus.REJECTED
    assert "malware_rejected" in names and "malware_object_delete_failed" in names


@sync
async def test_fr_ing_08_oversized_reply_is_unavailable() -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readexactly(10)
        while struct.unpack("!L", await reader.readexactly(4))[0]:
            pass
        writer.write(b"x" * 200_000)  # no terminator within the stream limit
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        with pytest.raises(ScannerUnavailableError):
            await ClamdScanner("127.0.0.1", port, timeout_s=5).scan(_gen(b"a"))
