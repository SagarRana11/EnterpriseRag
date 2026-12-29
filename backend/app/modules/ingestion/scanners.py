"""Malware scanning (FR-ING-08, C-ARCH-3). Own clamd INSTREAM client over TCP (D-0043): the
`clamd` package is unmaintained. Protocol: `zINSTREAM\\0`, then chunks prefixed with a 4-byte
big-endian length, then a zero-length chunk; clamd answers `stream: OK` or
`stream: <signature> FOUND`."""

import asyncio
import contextlib
import html
import logging
import re
import struct
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from app.core.config import Settings
from app.core.guardrails.injection import heuristic_rule, rule_signals
from app.core.guardrails.risk import InjectionRiskAssessor, RiskDocument, RiskSection
from app.core.logging import security_logger
from app.modules.ingestion.models import DocumentVersion, VersionStatus
from app.modules.ingestion.repository import IngestionRepository
from app.modules.ingestion.schemas import ParsedDocument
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
    version.current_step = None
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


# --- Prompt-injection detection (FR-ING-10, FR-GRD-12) ------------------------------------------
# Quarantine on a hit stays as it was (D-0039); only the detector changed.


@dataclass(frozen=True)
class InjectionResult:
    """FR-INJ-09: document risk level from the injection scan."""

    level: str = "benign"  # benign | suspicious | malicious
    rule: str | None = None  # first rule behind the level, for the quarantine reason
    reason: str | None = None
    rules: tuple[str, ...] = ()
    score: float = 0.0
    excerpt: str | None = None
    incomplete: bool = False  # FR-RRV-04

    @property
    def hit(self) -> bool:
        return self.level == "malicious"


class InjectionDetector(Protocol):
    async def detect(self, title: str, document: ParsedDocument) -> InjectionResult: ...


class HeuristicInjectionDetector:
    """Document rules only (D-0118); no model. A match is malicious (tests and fallback)."""

    async def detect(self, title: str, document: ParsedDocument) -> InjectionResult:
        rule = heuristic_rule(document.text)
        if rule is None:
            return InjectionResult()
        return InjectionResult("malicious", rule, f"rule {rule}", (rule,), 1.0)


def risk_sections(document: ParsedDocument) -> list[RiskSection]:
    """FR-INJ-04: consecutive elements under the same heading path form one section."""
    sections: list[RiskSection] = []
    path: tuple[str, ...] | None = None
    texts: list[str] = []
    for e in document.elements:
        here = tuple(e.section)
        if e.kind == "heading":
            here = here[:-1]  # a heading's path ends with itself; it opens the next section
        if here != path and texts:
            sections.append(RiskSection(path or (), "\n".join(texts)))
            texts = []
        path = tuple(e.section) if e.kind == "heading" else here
        if e.kind != "heading" and e.text.strip():
            texts.append(e.text)
    if texts:
        sections.append(RiskSection(path or (), "\n".join(texts)))
    return sections


SPREADSHEETS = (".xlsx", ".csv")
_ROW = re.compile(r"^\s*\|(.*)\|\s*$")
_ROW_RULE = re.compile(r"^[\s|:-]+$")
_WORD = re.compile(r"[^\W\d_]{2,}")
_EMAIL = re.compile(r"^[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+$")
_MIN_WORDS = 3
# Text without spaces between words (Chinese, an encoded string) counts by its letters.
_MIN_LETTERS = 20
_COLUMN_CHARS = 60


def _has_wording(text: str) -> bool:
    if _EMAIL.match(text):
        return False
    words = sum(bool(_WORD.search(w)) for w in text.split())
    return words >= _MIN_WORDS or sum(c.isalpha() for c in text) >= _MIN_LETTERS


def _rows(text: str) -> list[list[str]]:
    """The cells of each table row; a line that is no table row is one cell."""
    rows = []
    for line in text.split("\n"):
        if not line.strip() or _ROW_RULE.match(line):
            continue
        row = _ROW.match(line)
        # The parser writes a pipe inside a cell as an entity, so a pipe always ends a cell.
        cells = row[1].split("|") if row else [line]
        rows.append([html.unescape(c).strip() for c in cells])
    return rows


def sheet_sections(document: ParsedDocument) -> list[RiskSection]:
    """FR-INJ-14: a spreadsheet is mostly names, codes and amounts, which hold no instruction
    and take the model minutes. A section is one cell with wording, or the wording cells of a
    row together; each different text once. The rules read every cell and every row."""
    sections: dict[str, RiskSection] = {}
    checked: dict[str, bool] = {}  # large tables repeat their cells

    def add(text: str, path: tuple[str, ...]) -> None:
        sections.setdefault(text, RiskSection(path, text))

    for e in document.elements:
        path = tuple(e.section)
        if e.kind != "table":
            if e.kind != "heading" or _has_wording(e.text):
                add(e.text, path)
            continue
        rows = _rows(e.text)
        header = rows[0] if rows else []
        for row in rows:
            wording = []
            for i, cell in enumerate(row):
                if cell not in checked:
                    checked[cell] = _has_wording(cell)
                    if checked[cell] or rule_signals(cell):
                        column = header[i][:_COLUMN_CHARS] if i < len(header) else ""
                        named = column and row is not header
                        add(cell, (*path, column) if named else path)
                if checked[cell]:
                    wording.append(cell)
            whole = " ".join(c for c in row if c)
            if rule_signals(whole):
                add(whole, path)
            elif len(wording) > 1:
                add(" ".join(dict.fromkeys(wording)), path)  # a merged cell repeats its text
    return [s for s in sections.values() if s.text.strip()]


class RiskInjectionDetector:
    """Spec 015: contextual risk assessment of the parsed document. A model error propagates
    so the job retries; the scan is never skipped (BR-INJ-03)."""

    def __init__(self, assessor: InjectionRiskAssessor) -> None:
        self._assessor = assessor

    async def detect(self, title: str, document: ParsedDocument) -> InjectionResult:
        by_cell = title.lower().endswith(SPREADSHEETS)
        sections = sheet_sections(document) if by_cell else risk_sections(document)
        result = await self._assessor.assess(RiskDocument(title, sections))
        top = next((c for c in result.candidates if c.level == result.level), None)
        if top is None or result.level.label == "benign":
            return InjectionResult()
        return InjectionResult(
            result.level.label,
            top.rules[0] if top.rules else None,
            top.reason,
            top.rules,
            top.score,
            top.excerpt,
            result.incomplete,
        )
