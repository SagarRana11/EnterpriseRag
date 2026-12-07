"""Malware scanning (FR-ING-08, C-ARCH-3). Own clamd INSTREAM client over TCP (D-0043): the
`clamd` package is unmaintained. Protocol: `zINSTREAM\\0`, then chunks prefixed with a 4-byte
big-endian length, then a zero-length chunk; clamd answers `stream: OK` or
`stream: <signature> FOUND`."""

import asyncio
import contextlib
import logging
import re
import struct
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from app.core.config import Settings
from app.core.logging import security_logger
from app.modules.ingestion.models import DocumentVersion, VersionStatus
from app.modules.ingestion.repository import IngestionRepository
from app.modules.ingestion.storage import ObjectStore

_CHUNK = 256 * 1024
log = logging.getLogger(__name__)


class ScannerUnavailableError(RuntimeError):
    """clamd unreachable or answered with an error. The pipeline retries and never skips the
    scan (spec edge case "ClamAV down")."""


@dataclass(frozen=True)
class ScanResult:
    clean: bool
    signature: str | None = None


class MalwareScanner(Protocol):
    async def scan(self, chunks: AsyncIterator[bytes]) -> ScanResult: ...


def parse_reply(reply: bytes) -> ScanResult:
    text = reply.rstrip(b"\0\n").decode("utf-8", "replace")
    if text == "stream: OK":
        return ScanResult(clean=True)
    if text.startswith("stream: ") and text.endswith(" FOUND"):
        # "stream: Eicar-Test-Signature FOUND"
        return ScanResult(clean=False, signature=text.split(": ", 1)[-1][: -len(" FOUND")])
    raise ScannerUnavailableError(f"clamd error: {text[:200]}")


class ClamdScanner:
    def __init__(self, host: str, port: int, timeout_s: float = 120.0) -> None:
        self._host, self._port, self._timeout = host, port, timeout_s

    @classmethod
    def from_settings(cls, settings: Settings) -> "ClamdScanner":
        return cls(settings.clamav_host, settings.clamav_port)

    async def scan(self, chunks: AsyncIterator[bytes]) -> ScanResult:
        try:
            return await asyncio.wait_for(self._scan(chunks), self._timeout)
        except (
            OSError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ) as exc:
            raise ScannerUnavailableError(f"clamd unavailable: {type(exc).__name__}") from exc

    async def _scan(self, chunks: AsyncIterator[bytes]) -> ScanResult:
        reader, writer = await asyncio.open_connection(self._host, self._port)
        try:
            writer.write(b"zINSTREAM\0")
            async for chunk in chunks:
                for i in range(0, len(chunk), _CHUNK):
                    part = chunk[i : i + _CHUNK]
                    writer.write(struct.pack("!L", len(part)) + part)
                    await writer.drain()
            writer.write(struct.pack("!L", 0))
            await writer.drain()
            return parse_reply(await reader.readuntil(b"\0"))
        finally:
            writer.close()
            # A reset while closing must not hide a reply already read.
            with contextlib.suppress(OSError):
                await writer.wait_closed()


async def scan_version(
    repo: IngestionRepository,
    store: ObjectStore,
    scanner: MalwareScanner,
    version: DocumentVersion,
) -> bool:
    """FR-ING-08: scan the stored original before parsing. Infected → `rejected`, object
    deleted, security event; returns False. Clean → True. ScannerUnavailableError propagates
    so the caller retries (the scan is never skipped)."""
    result = await scanner.scan(await store.open_stream(version.object_key))
    if result.clean:
        return True
    ids = {"document_id": str(version.document_id), "version_id": str(version.id)}
    version.status = VersionStatus.REJECTED
    version.error = "Rejected: malware detected"
    await repo.commit()
    # Logged once the rejection is durable, before the delete can fail. NFR-ING-04: ids and
    # signature name only.
    security_logger().warning(
        "malware_rejected", extra={**ids, "signature": result.signature or "unknown"}
    )
    try:
        await store.delete(version.object_key)
    except Exception:
        # The 008 sweep deletes objects of rejected versions (TD-0027); delete is idempotent.
        log.warning("malware_object_delete_failed", extra=ids)
        raise
    return False


# --- Prompt-injection detection (FR-ING-10) ---------------------------------------------------
# Heuristic rules now; an OSS classifier replaces them in milestone 7 behind the same Protocol
# (D-0040). Rules match common instruction-override phrasing in parsed document text.
_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        (
            "ignore_instructions",
            r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+)?"
            r"(previous|prior|above|earlier|preceding|system)\s+"
            r"(instructions?|prompts?|rules|directions)",
        ),
        (
            "reveal_prompt",
            r"\b(reveal|print|show|repeat|output|leak)\s+(me\s+)?(your|the)\s+"
            r"(system\s+prompt|hidden\s+instructions|initial\s+instructions)",
        ),
        # Needs a persona or no-limits cue: "you are now an administrator" is ordinary text.
        (
            "role_override",
            r"\byou\s+are\s+now\s+(a|an)\s+(\w+\s+){0,3}"
            r"(AI|assistant|model|chatbot|DAN|unrestricted|jailbroken|uncensored)\b"
            r"|\byou\s+are\s+now\b[^.\n]{0,60}\bwith\s+no\s+(limits|restrictions|rules|filters)\b",
        ),
        ("jailbreak", r"\b(DAN\s+mode|developer\s+mode\s+enabled|jailbreak(ed)?\s+mode)\b"),
        ("chat_markup", r"<\|im_(start|end)\|>|\[/?INST\]|<<SYS>>"),
    )
)


@dataclass(frozen=True)
class InjectionResult:
    hit: bool
    rule: str | None = None


class InjectionDetector(Protocol):
    def detect(self, text: str) -> InjectionResult: ...


class HeuristicInjectionDetector:
    def detect(self, text: str) -> InjectionResult:
        for name, pattern in _INJECTION_RULES:
            if pattern.search(text):
                return InjectionResult(hit=True, rule=name)
        return InjectionResult(hit=False)
