"""Ingestion pipeline for one version (plan "Pipeline"; FR-ING-04, FR-ING-06, FR-ING-12).

pending → processing → scan → parse → parsed.json → ready, then the version becomes active if
it is newer than the current active one. After parsing: injection scan (009), then PII
redaction (010, D-0051) before parsed.json is written. Free of Arq: `RetryLater` tells the
job wrapper to re-run later.
"""

import asyncio
import functools
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from prometheus_client import Counter
from sqlalchemy.exc import SQLAlchemyError

from app.core import tracing
from app.core.ai.vision import PictureDescriber, VisionUnavailable
from app.core.jobs import RetryLater as RetryLater
from app.core.jobs import backoff_s
from app.core.logging import security_logger
from app.core.metrics import REGISTRY
from app.modules.ingestion.gate import ReviewGate, review_version
from app.modules.ingestion.models import DocumentVersion, VersionStatus
from app.modules.ingestion.notify import NULL_NOTIFIER, IndexNotifier, notify_activated
from app.modules.ingestion.parsing import DocumentParser, EncryptedDocumentError
from app.modules.ingestion.redaction import PiiRedactor
from app.modules.ingestion.repository import PipelineRepository
from app.modules.ingestion.scanners import (
    InjectionDetector,
    MalwareScanner,
    ScannerUnavailableError,
    scan_version,
)
from app.modules.ingestion.schemas import CheckName, ParsedDocument, ParsedElement
from app.modules.ingestion.storage import ObjectNotFoundError, ObjectStore, parsed_key

# FR-ING-12 (D-0039): up to 3 retries after the first failed parse, exponential backoff.
MAX_PARSE_RETRIES = 3
BACKOFF_BASE_S = 10
# Spec edge case "ClamAV down": the scan is retried, never skipped.
SCANNER_RETRY_S = 60

ERR_PARSE = "Failed: the document could not be parsed"
ERR_ENCRYPTED = "Failed: the document is password-protected"
ERR_MISSING = "Failed: the original file is missing"

log = logging.getLogger(__name__)
# FR-INJ-13: documents by injection risk level.
RISK_LEVELS = Counter(
    "ingestion_injection_risk_total",
    "Ingested versions by injection risk level",
    ["level"],
    registry=REGISTRY,
)


def telemetry_risk(level: str) -> None:
    RISK_LEVELS.labels(level).inc()


class RiskEventSink(Protocol):
    """FR-INJ-10: `guardrails.service.DocumentRiskEvents`, injected by the worker wiring."""

    async def record(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version_id: uuid.UUID,
        level: str,
        reason: str,
        rules: Sequence[str],
        score: float,
        excerpt: str | None,
    ) -> None: ...


@dataclass(frozen=True)
class PipelineDeps:
    repo: PipelineRepository
    store: ObjectStore
    scanner: MalwareScanner
    parser: DocumentParser
    injection: InjectionDetector
    redactor: PiiRedactor
    notifier: IndexNotifier = field(default=NULL_NOTIFIER)
    # Spec 006: None turns picture description off (NFR-FIG-03).
    describer: PictureDescriber | None = None
    max_pictures: int = 30
    vision_concurrency: int = 2  # FR-FIG-21
    risk_events: RiskEventSink | None = None  # FR-INJ-10
    gate: ReviewGate | None = None  # FR-PII-12: used while PII_REVIEW_ENABLED is on


_MERMAID = re.compile(r"```mermaid.*?```", re.DOTALL)


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_CHECKED_DIGITS = 3


def _long_numbers(text: str) -> set[str]:
    numbers = (re.sub(r"\D", "", n) for n in _NUMBER.findall(text))
    return {n for n in numbers if len(n) >= _CHECKED_DIGITS}


async def _read_formula(describer: PictureDescriber, image_png: bytes, ocr: str) -> str:
    """FR-FIG-26: a vision model can change a number (20,00,000 -> 20,000,000), and a wrong
    formula is worse than a missing one. Text recognition loses fractions but copies long
    numbers well, so each one it read must be in the answer."""
    text = await describer.read_formula(image_png)
    if not _long_numbers(ocr) <= _long_numbers(text):
        raise VisionUnavailable("numbers_differ")
    return text


async def _describe_one(
    deps: PipelineDeps, e: ParsedElement, gate: asyncio.Semaphore, ids: dict[str, str]
) -> str | None:
    """One vision call under the concurrency gate; None when it failed (FR-FIG-05)."""
    assert deps.describer is not None and e.image_png  # noqa: S101  # checked by the caller
    async with gate:
        try:
            with tracing.step(
                "vision.describe",
                as_type="generation",
                model=getattr(deps.describer, "model", None),
                input={
                    "image": tracing.image(e.image_png) if tracing.content_enabled() else None,
                    "caption": e.caption,
                    "context": e.context,
                    "page": e.page,
                    "section": e.section,
                },
            ) as span:
                if e.formula is None:
                    text = await deps.describer.describe(e.image_png, e.context)
                else:
                    text = await _read_formula(deps.describer, e.image_png, e.formula)
                span.update(output=text)
                return text
        except Exception as exc:
            # NFR-FIG-02: ids, page, type name and a fixed reason word only (FR-FIG-24).
            log.warning(
                "ingestion_figure_skipped",
                extra={
                    **ids,
                    "page": str(e.page),
                    "error": type(exc).__name__,
                    "reason": getattr(exc, "reason", "unknown"),
                },
            )
            return None


async def describe_figures(
    deps: PipelineDeps, parsed: ParsedDocument, ids: dict[str, str]
) -> tuple[ParsedDocument, int, int]:
    """Fill each `figure` element with the vision model's description, up to `max_pictures` in
    reading order, pictures before formulas (FR-FIG-25), `vision_concurrency` calls at a time;
    output keeps reading order (FR-FIG-04, FR-FIG-21). Figures not described are
    dropped and the version goes on (FR-FIG-05). Never raises, so a vision outage does not use
    the parse retry budget."""
    figures = [i for i, e in enumerate(parsed.elements) if e.kind == "figure"]
    total = len(figures)
    # FR-FIG-25: a page full of formulas must not use up the cap before the pictures.
    queue = sorted(figures, key=lambda i: parsed.elements[i].formula is not None)
    if total == 0:
        return parsed, 0, 0
    todo = (
        [i for i in queue[: deps.max_pictures] if parsed.elements[i].image_png]
        if deps.describer is not None
        else []
    )
    gate = asyncio.Semaphore(deps.vision_concurrency)
    results = await asyncio.gather(
        *(_describe_one(deps, parsed.elements[i], gate, ids) for i in todo)
    )
    texts = dict(zip(todo, results, strict=True))
    elements = []
    described = 0
    for i, e in enumerate(parsed.elements):
        if e.kind != "figure":
            elements.append(e)
            continue
        text = texts.get(i)
        if text is None:
            # FR-FIG-09: a dropped figure keeps its caption as text, so the title stays indexed.
            if e.caption:
                elements.append(
                    ParsedElement(kind="text", text=e.caption, page=e.page, section=e.section)
                )
            continue
        described += 1
        if e.formula is not None:  # FR-FIG-25: body text, so it stays with its explanation
            elements.append(ParsedElement(kind="text", text=text, page=e.page, section=e.section))
            continue
        if e.chart:  # FR-FIG-19: the model draws flowcharts of axis ticks
            text = _MERMAID.sub("", text).strip()
        if e.caption:  # FR-FIG-09
            text = f"{e.caption}\n\n{text}"
        elements.append(e.model_copy(update={"text": text, "image_png": None, "context": None}))
    log.info("ingestion_figures", extra={**ids, "total": str(total), "described": str(described)})
    return parsed.model_copy(update={"elements": elements}), total, described


def _element_view(e: ParsedElement) -> dict[str, object]:
    return {"kind": e.kind, "page": e.page, "section": e.section, "text": e.text}


def _figures_view(elements: list[ParsedElement]) -> list[dict[str, object]]:
    return [{**_element_view(e), "caption": e.caption} for e in elements if e.kind == "figure"]


def _elements_view(elements: list[ParsedElement]) -> list[dict[str, object]]:
    return [_element_view(e) for e in elements]


def parse_backoff_s(failures: int) -> float:
    """Delay before parse retry number `failures` (1-based): 10, 20, 40 s."""
    return backoff_s(failures, BACKOFF_BASE_S)


def _ids(v: DocumentVersion) -> dict[str, str]:
    # NFR-ING-04: ids only in logs.
    return {"document_id": str(v.document_id), "version_id": str(v.id)}


async def _start(deps: PipelineDeps, version: DocumentVersion, step: CheckName) -> None:
    """FR-ING-20: committed before the step runs, with the results of the steps before it, so
    someone watching sees the checks finish one by one."""
    version.current_step = step
    await deps.repo.commit()


def _clear_progress(version: DocumentVersion) -> None:
    """A run that starts over, or failed, must not show results of the run before it."""
    version.current_step = None
    version.figures_total = None
    version.figures_described = None
    version.injection_risk = None
    version.injection_reason = None
    version.injection_incomplete = False


async def _fail(deps: PipelineDeps, version: DocumentVersion, message: str) -> None:
    _clear_progress(version)
    version.status = VersionStatus.FAILED
    version.error = message
    await deps.repo.commit()
    log.warning("ingestion_failed", extra=_ids(version))


def should_activate(current: DocumentVersion | None, version: DocumentVersion) -> bool:
    """FR-ING-04: an older version finishing late never replaces a newer active one."""
    return current is None or current.version < version.version


async def _activate(deps: PipelineDeps, version: DocumentVersion) -> bool:
    """`ready` is committed together with the active switch."""
    document = await deps.repo.document_by_id_for_update(version.document_id)
    if document is None or document.deleted_at is not None:
        return False
    current = (
        await deps.repo.version_by_id(document.active_version_id)
        if document.active_version_id
        else None
    )
    if should_activate(current, version):
        document.active_version_id = version.id
        return True
    return False


async def _redact(
    deps: PipelineDeps, version: DocumentVersion, parsed: ParsedDocument
) -> list[str]:
    """FR-ING-11: only redacted text is stored; the original object stays unchanged."""
    with tracing.step("pii_redaction") as span:
        span.record(input=functools.partial(_elements_view, parsed.elements))
        redacted = await deps.redactor.redact(parsed)
        span.record(
            output=lambda: {
                "entities": redacted.entities,
                "elements": [_element_view(e) for e in redacted.document.elements],
            }
        )
    await deps.store.put_bytes(
        parsed_key(version.tenant_id, version.document_id, version.version),
        redacted.document.model_dump_json().encode(),
        "application/json",
    )
    return redacted.entities


async def process_version(deps: PipelineDeps, version_id: uuid.UUID) -> VersionStatus | None:
    """Run the pipeline once. Returns the version's status after this run (None if the
    version does not exist). Raises RetryLater when the job must run again later."""
    repo = deps.repo
    version = await repo.version_by_id_for_update(version_id)
    if version is None:
        await repo.rollback()
        return None
    # Read before rollback: rollback expires ORM rows (L-0014).
    status = VersionStatus(version.status)
    # Idempotent: ready/failed/quarantined/rejected versions change only via Admin actions.
    if status not in (VersionStatus.PENDING, VersionStatus.PROCESSING):
        await repo.rollback()
        return status
    document = await repo.document_by_id_for_update(version.document_id)
    if document is None or document.deleted_at is not None:
        await repo.rollback()  # BR-ING-04: soft-deleted documents are not processed
        return status
    version.status = VersionStatus.PROCESSING
    _clear_progress(version)  # the run before may have been killed half way
    if version.attempts == 0:
        version.current_step = "malware"
    await repo.commit()

    gate = deps.gate if deps.gate is not None and deps.gate.enabled else None
    # attempts counts parse runs started; a version with attempts > 0 already passed the scan.
    if version.attempts == 0:
        try:
            clean = await scan_version(repo, deps.store, deps.scanner, version)
        except ScannerUnavailableError:
            version.status = VersionStatus.PENDING
            version.current_step = None
            await repo.commit()
            log.warning("ingestion_scanner_unavailable", extra=_ids(version))
            raise RetryLater(SCANNER_RETRY_S) from None
        except ObjectNotFoundError:
            await _fail(deps, version, ERR_MISSING)
            return VersionStatus.FAILED
        if not clean:
            return VersionStatus.REJECTED

    # Counted and committed before parsing, so a run that times out or kills the worker (OOM)
    # still uses up an attempt and the version ends `failed`, not retried forever.
    if version.attempts > MAX_PARSE_RETRIES:
        await _fail(deps, version, ERR_PARSE)
        return VersionStatus.FAILED
    version.attempts += 1
    await _start(deps, version, "parsing")
    try:
        # FR-TRC-03: one trace per run, grouped with the index run by document id.
        with tracing.step(
            "ingest_version",
            session_id=str(version.document_id),
            input={"filename": version.filename, "version": version.version},
            metadata=_ids(version),
        ) as root:
            data = await deps.store.get_bytes(version.object_key)
            parsed = await deps.parser.parse(data, version.filename)
            del data
            await _start(deps, version, "picture_description")
            # FR-FIG-06: before the injection scan and redaction, so both cover model output.
            with tracing.step("describe_figures") as span:
                span.record(input=functools.partial(_figures_view, parsed.elements))
                parsed, figures_total, figures_described = await describe_figures(
                    deps, parsed, _ids(version)
                )
                span.update(output={"total": figures_total, "described": figures_described})
            version.figures_total = figures_total
            version.figures_described = figures_described
            await _start(deps, version, "prompt_injection")
            with tracing.step("injection_scan") as span:
                span.record(input=functools.partial(_elements_view, parsed.elements))
                injection = await deps.injection.detect(version.filename, parsed)
                # FR-INJ-13: spans carry content only with LANGFUSE_TRACE_CONTENT (D-0094).
                span.update(
                    output={
                        "level": injection.level,
                        "rules": list(injection.rules),
                        "score": round(injection.score, 3),
                        "reason": injection.reason,
                        "excerpt": injection.excerpt,
                    }
                )
            # Saved with the step, so a flagged document never shows this check as passed.
            version.injection_risk = injection.level
            version.injection_reason = (
                (injection.reason or "")[:500] or None if injection.level != "benign" else None
            )
            version.injection_incomplete = injection.incomplete
            entities: list[str] = []
            if gate is not None and injection.hit:
                # FR-PII-12: nothing else reads it before a manager releases it.
                await gate.hold(review_version(document, version), parsed)
            elif gate is not None:
                await _start(deps, version, "pii")
                await gate.open(review_version(document, version), parsed)
            else:
                await _start(deps, version, "pii")
                entities = await _redact(deps, version, parsed)
            root.update(output={"elements": len(parsed.elements)})
            del parsed
    except ObjectNotFoundError:
        await _fail(deps, version, ERR_MISSING)
        return VersionStatus.FAILED
    except EncryptedDocumentError:
        await _fail(deps, version, ERR_ENCRYPTED)  # retrying cannot help (plan)
        return VersionStatus.FAILED
    except SQLAlchemyError:
        raise  # the session is unusable; the sweep queues the version again
    except Exception as exc:
        # ParseError, or a store error: both use the FR-ING-12 retry budget. Type name only.
        extra = {**_ids(version), "attempt": str(version.attempts), "error": type(exc).__name__}
        if version.attempts > MAX_PARSE_RETRIES:
            await _fail(deps, version, ERR_PARSE)
            return VersionStatus.FAILED
        _clear_progress(version)
        await repo.commit()
        log.warning("ingestion_parse_retry", extra=extra)
        raise RetryLater(parse_backoff_s(version.attempts)) from None

    version.error = None
    version.current_step = None
    version.pii_entities = entities
    version.needs_review = gate is not None
    version.reviewed = False
    # FR-RRV-09: a review counts for the assessment it was made on.
    version.injection_reviewed_at = None
    version.injection_reviewed_by = None
    if injection.level != "benign":
        telemetry_risk(injection.level)
        if deps.risk_events is not None:
            # Error handling: a failed write fails the job so it retries.
            await deps.risk_events.record(
                version.tenant_id,
                version.document_id,
                version.id,
                injection.level,
                injection.reason or "",
                injection.rules,
                injection.score,
                injection.excerpt,
            )
    else:
        telemetry_risk("benign")
    if injection.hit:
        # FR-ING-10, FR-INJ-09: parsed.json is kept so an Admin approve needs no re-run. Reason
        # names the rule or the judge only, never the matched text (NFR-ING-04).
        version.status = VersionStatus.QUARANTINED
        version.quarantine_reason = (
            f"Prompt-injection rule matched: {injection.rule}"
            if injection.rule
            else "Prompt-injection risk: malicious"
        )
        await repo.commit()
        security_logger().warning(
            "document_quarantined", extra={**_ids(version), "rule": injection.rule or ""}
        )
        return VersionStatus.QUARANTINED
    if gate is not None:
        version.status = VersionStatus.AWAITING_REVIEW
        await repo.commit()
        log.info("ingestion_awaiting_review", extra=_ids(version))
        return VersionStatus.AWAITING_REVIEW
    version.status = VersionStatus.READY
    activated = await _activate(deps, version)
    tenant_id, document_id = version.tenant_id, version.document_id
    await repo.commit()
    log.info("ingestion_ready", extra=_ids(version))
    if activated:
        await notify_activated(deps.notifier, tenant_id, document_id)  # FR-CHK-01
    return VersionStatus.READY
