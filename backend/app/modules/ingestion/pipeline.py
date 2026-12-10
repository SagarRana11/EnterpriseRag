"""Ingestion pipeline for one version (plan "Pipeline"; FR-ING-04, FR-ING-06, FR-ING-12).

pending → processing → scan → parse → parsed.json → ready, then the version becomes active if
it is newer than the current active one. After parsing: injection scan (009), then PII
redaction (010, D-0051) before parsed.json is written. Free of Arq: `RetryLater` tells the
job wrapper to re-run later.
"""

import logging
import uuid
from dataclasses import dataclass, field

from app.core.logging import security_logger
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


class RetryLater(Exception):  # noqa: N818  # a signal, not an error
    def __init__(self, defer_s: float) -> None:
        super().__init__(f"retry in {defer_s}s")
        self.defer_s = defer_s


@dataclass(frozen=True)
class PipelineDeps:
    repo: PipelineRepository
    store: ObjectStore
    scanner: MalwareScanner
    parser: DocumentParser
    injection: InjectionDetector
    redactor: PiiRedactor
    notifier: IndexNotifier = field(default=NULL_NOTIFIER)


def parse_backoff_s(failures: int) -> float:
    """Delay before parse retry number `failures` (1-based): 10, 20, 40 s."""
    return float(BACKOFF_BASE_S * 2 ** (failures - 1))


def _ids(v: DocumentVersion) -> dict[str, str]:
    # NFR-ING-04: ids only in logs.
    return {"document_id": str(v.document_id), "version_id": str(v.id)}


async def _fail(deps: PipelineDeps, version: DocumentVersion, message: str) -> None:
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
    await repo.commit()

    # attempts counts parse runs started; a version with attempts > 0 already passed the scan.
    if version.attempts == 0:
        try:
            clean = await scan_version(repo, deps.store, deps.scanner, version)
        except ScannerUnavailableError:
            version.status = VersionStatus.PENDING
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
    await repo.commit()
    try:
        data = await deps.store.get_bytes(version.object_key)
        parsed = await deps.parser.parse(data, version.filename)
        del data
        injection = deps.injection.detect(parsed.text)
        # FR-ING-11: only redacted text is stored; the original object stays unchanged.
        redacted = await deps.redactor.redact(parsed)
        del parsed
        await deps.store.put_bytes(
            parsed_key(version.tenant_id, version.document_id, version.version),
            redacted.document.model_dump_json().encode(),
            "application/json",
        )
    except ObjectNotFoundError:
        await _fail(deps, version, ERR_MISSING)
        return VersionStatus.FAILED
    except EncryptedDocumentError:
        await _fail(deps, version, ERR_ENCRYPTED)  # retrying cannot help (plan)
        return VersionStatus.FAILED
    except Exception as exc:
        # ParseError, or a store error: both use the FR-ING-12 retry budget. Type name only.
        extra = {**_ids(version), "attempt": str(version.attempts), "error": type(exc).__name__}
        if version.attempts > MAX_PARSE_RETRIES:
            await _fail(deps, version, ERR_PARSE)
            return VersionStatus.FAILED
        log.warning("ingestion_parse_retry", extra=extra)
        raise RetryLater(parse_backoff_s(version.attempts)) from None

    version.error = None
    version.pii_entities = redacted.entities
    if injection.hit:
        # FR-ING-10: parsed.json is kept so an Admin approve needs no re-run. Reason names the
        # rule only, never the matched text (NFR-ING-04).
        version.status = VersionStatus.QUARANTINED
        version.quarantine_reason = f"Prompt-injection rule matched: {injection.rule}"
        await repo.commit()
        security_logger().warning(
            "document_quarantined", extra={**_ids(version), "rule": injection.rule or ""}
        )
        return VersionStatus.QUARANTINED
    version.status = VersionStatus.READY
    activated = await _activate(deps, version)
    tenant_id, document_id = version.tenant_id, version.document_id
    await repo.commit()
    log.info("ingestion_ready", extra=_ids(version))
    if activated:
        await notify_activated(deps.notifier, tenant_id, document_id)  # FR-CHK-01
    return VersionStatus.READY
