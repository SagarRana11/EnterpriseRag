"""Google Drive connector logic (FR-ING-13, FR-ING-14, FR-ING-15, BR-ING-04, D-0056).
Internal to ingestion: routes and worker jobs call it; other modules do not."""

import hashlib
import logging
import secrets
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, BinaryIO, Literal, Protocol, cast

from sqlalchemy.exc import IntegrityError

from app.modules.access.schemas import Classification
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion.gdrive import (
    DriveClient,
    DriveClientFactory,
    DriveFile,
    DriveFileTooLargeError,
    DriveNotFoundError,
    OAuthClient,
    TokenCipher,
    TokenRevokedError,
    new_code_verifier,
    valid_drive_id,
)
from app.modules.ingestion.models import (
    ConnectionStatus,
    Document,
    GdriveConnection,
    GdriveFolder,
    Source,
)
from app.modules.ingestion.repository import GdriveRepository
from app.modules.ingestion.schemas import (
    DocumentAccess,
    DriveItemOut,
    GdriveConnectionOut,
    GdriveFolderOut,
    GdriveImportOut,
    SyncResult,
)
from app.modules.ingestion.service import (
    ConflictError,
    Enqueuer,
    NotFoundError,
    enqueue,
    event,
    store_version,
)
from app.modules.ingestion.storage import ObjectStore
from app.modules.ingestion.validation import UploadRejectedError, validate_upload

SYNC_JOB = "gdrive_sync"
IMPORT_JOB = "gdrive_import"
STATE_TTL_S = 600  # D-0056: one-time OAuth state lives 10 minutes
# Bounds the folder walk against cycles (a folder can have several parents) and deep trees.
MAX_DEPTH = 20
# Re-check the connection every N files so a disconnect stops a large folder quickly.
LIVENESS_EVERY = 20
# FR-ING-19: longer than the import job may run, so a file still downloading was interrupted.
IMPORT_LOST_AFTER = timedelta(minutes=35)
_SPOOL_BYTES = 8 * 1024 * 1024

log = logging.getLogger(__name__)


class StateStore(Protocol):
    """One-time OAuth state (D-0056). `pop` returns the value at most once."""

    async def put(self, key: str, value: dict[str, str], ttl_s: int) -> None: ...
    async def pop(self, key: str) -> dict[str, str] | None: ...


class SyncEnqueuer(Protocol):
    async def enqueue_sync(self, tenant_id: uuid.UUID) -> None: ...
    async def enqueue_import(
        self, tenant_id: uuid.UUID, file_ids: list[str], access: DocumentAccess
    ) -> bool:
        """False when the same import is already queued or running."""
        ...


class ImportLog(Protocol):
    async def put(self, tenant_id: uuid.UUID, items: list[GdriveImportOut]) -> None: ...
    async def all(self, tenant_id: uuid.UUID) -> list[GdriveImportOut]: ...


class ConnectorUnavailableError(Exception):
    """No (active) Drive connection for the tenant."""


class InvalidStateError(Exception):
    pass


def sync_job_id(tenant_id: uuid.UUID) -> str:
    # One queued sync per tenant: manual and scheduled requests collapse in Arq.
    return f"gdrive-sync:{tenant_id}"


def import_job_id(tenant_id: uuid.UUID, file_ids: list[str]) -> str:
    # Same picked set while queued collapses to one job (double-click, D-0060).
    digest = hashlib.sha256("\n".join(sorted(file_ids)).encode()).hexdigest()[:16]
    return f"gdrive-import:{tenant_id}:{digest}"


def _connection_out(c: GdriveConnection) -> GdriveConnectionOut:
    return GdriveConnectionOut(
        account_email=c.account_email,
        status=ConnectionStatus(c.status).value,
        created_by=c.created_by,
        created_at=c.created_at,
    )


def _folder_out(f: GdriveFolder) -> GdriveFolderOut:
    return GdriveFolderOut(
        id=f.id,
        folder_id=f.folder_id,
        name=f.name,
        department_ids=list(f.department_ids),
        classification=Classification(f.classification),
        category_id=f.category_id,
        last_synced_at=f.last_synced_at,
    )


async def authorization_url(states: StateStore, oauth: OAuthClient, admin: CurrentUser) -> str:
    state = secrets.token_urlsafe(32)
    verifier = new_code_verifier()
    await states.put(
        f"gdrive-oauth:{state}",
        {"tenant_id": str(admin.tenant_id), "user_id": str(admin.id), "verifier": verifier},
        STATE_TTL_S,
    )
    return oauth.authorization_url(state, verifier)


async def complete_oauth(
    repo: GdriveRepository,
    states: StateStore,
    oauth: OAuthClient,
    cipher: TokenCipher,
    state: str,
    code: str,
) -> None:
    """FR-ING-13: bind the callback to the Admin who asked (D-0056), store the token
    encrypted, replace any earlier connection of the tenant (folders are kept)."""
    data = await states.pop(f"gdrive-oauth:{state}")
    if data is None:
        raise InvalidStateError
    tenant_id, user_id = uuid.UUID(data["tenant_id"]), uuid.UUID(data["user_id"])
    grant = await oauth.exchange(code, data["verifier"])
    connection = await repo.connection(tenant_id)
    if connection is None:
        connection = GdriveConnection(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            encrypted_refresh_token=cipher.encrypt(grant.refresh_token),
            account_email=grant.account_email[:320],
            status=ConnectionStatus.ACTIVE.value,
            created_by=user_id,
        )
        await repo.add_connection(connection)
    else:
        connection.encrypted_refresh_token = cipher.encrypt(grant.refresh_token)
        connection.account_email = grant.account_email[:320]
        connection.status = ConnectionStatus.ACTIVE.value
        connection.created_by = user_id
    await repo.commit()
    event("gdrive_connected", user_id=user_id, tenant_id=tenant_id, connection_id=connection.id)


async def get_connection(repo: GdriveRepository, admin: CurrentUser) -> GdriveConnectionOut:
    connection = await repo.connection(admin.tenant_id)
    if connection is None:
        raise NotFoundError("gdrive connection")
    return _connection_out(connection)


async def disconnect(repo: GdriveRepository, admin: CurrentUser) -> None:
    """Removes the token and folders; synced documents stay (BR-ING-04)."""
    if not await repo.delete_connection(admin.tenant_id):
        await repo.rollback()
        raise NotFoundError("gdrive connection")
    await repo.commit()
    event("gdrive_disconnected", user_id=admin.id, tenant_id=admin.tenant_id)


async def _active(repo: GdriveRepository, tenant_id: uuid.UUID) -> GdriveConnection:
    connection = await repo.connection(tenant_id)
    if connection is None or connection.status != ConnectionStatus.ACTIVE.value:
        raise ConnectorUnavailableError
    return connection


async def _mark_revoked(repo: GdriveRepository, connection: GdriveConnection) -> None:
    connection.status = ConnectionStatus.REVOKED.value
    await repo.commit()
    event("gdrive_token_revoked", tenant_id=connection.tenant_id, connection_id=connection.id)


async def add_folder(
    repo: GdriveRepository,
    cipher: TokenCipher,
    drive_factory: DriveClientFactory,
    admin: CurrentUser,
    folder_id: str,
    access: DocumentAccess,
) -> GdriveFolderOut:
    folder_id = folder_id.strip()
    if not valid_drive_id(folder_id):
        raise NotFoundError(folder_id)
    connection = await _active(repo, admin.tenant_id)
    if await repo.folder_by_drive_id(admin.tenant_id, folder_id) is not None:
        await repo.rollback()
        raise ConflictError("folder already registered")
    try:
        drive = drive_factory(cipher.decrypt(connection.encrypted_refresh_token))
        found = await drive.folder(folder_id)
    except TokenRevokedError:
        await _mark_revoked(repo, connection)
        raise ConnectorUnavailableError from None
    except DriveNotFoundError:
        await repo.rollback()
        raise NotFoundError(folder_id) from None
    folder = GdriveFolder(
        id=uuid.uuid4(),
        tenant_id=admin.tenant_id,
        connection_id=connection.id,
        folder_id=folder_id,
        name=found.name[:500] or folder_id,
        department_ids=list(dict.fromkeys(access.department_ids)),
        classification=access.classification.value,
        category_id=access.category_id,
    )
    try:
        await repo.add_folder(folder)
        out = _folder_out(folder)
        await repo.commit()
    except IntegrityError:
        # Concurrent add of the same folder (uq_gdrive_folders_tenant_folder).
        await repo.rollback()
        raise ConflictError("folder already registered") from None
    event("gdrive_folder_added", user_id=admin.id, folder_row_id=folder.id)
    return out


async def list_folders(repo: GdriveRepository, admin: CurrentUser) -> list[GdriveFolderOut]:
    return [_folder_out(f) for f in await repo.folders(admin.tenant_id)]


async def remove_folder(
    repo: GdriveRepository, admin: CurrentUser, folder_row_id: uuid.UUID
) -> None:
    folder = await repo.folder(admin.tenant_id, folder_row_id)
    if folder is None:
        raise NotFoundError(folder_row_id)
    await repo.delete_folder(folder)
    await repo.commit()
    event("gdrive_folder_removed", user_id=admin.id, folder_row_id=folder_row_id)


async def request_sync(repo: GdriveRepository, enqueuer: SyncEnqueuer, admin: CurrentUser) -> None:
    await _active(repo, admin.tenant_id)
    await repo.rollback()  # read-only
    await enqueuer.enqueue_sync(admin.tenant_id)
    event("gdrive_sync_requested", user_id=admin.id, tenant_id=admin.tenant_id)


async def _drive_for(
    repo: GdriveRepository,
    cipher: TokenCipher,
    drive_factory: DriveClientFactory,
    admin: CurrentUser,
) -> tuple[GdriveConnection, DriveClient]:
    connection = await _active(repo, admin.tenant_id)
    try:
        return connection, drive_factory(cipher.decrypt(connection.encrypted_refresh_token))
    except TokenRevokedError:
        await _mark_revoked(repo, connection)
        raise ConnectorUnavailableError from None


async def browse(
    repo: GdriveRepository,
    cipher: TokenCipher,
    drive_factory: DriveClientFactory,
    admin: CurrentUser,
    folder_id: str,
) -> list[DriveItemOut]:
    """D-0060: one level of the Admin's Drive for the picker; folders first, then by name."""
    folder_id = folder_id.strip() or "root"
    if not valid_drive_id(folder_id):
        raise NotFoundError(folder_id)
    connection, drive = await _drive_for(repo, cipher, drive_factory, admin)
    await repo.rollback()  # no transaction held across Drive calls
    try:
        children = await drive.children(folder_id)
    except TokenRevokedError:
        await _mark_revoked(repo, connection)
        raise ConnectorUnavailableError from None
    except DriveNotFoundError:
        raise NotFoundError(folder_id) from None
    items = [
        DriveItemOut(
            id=f.id,
            name=f.name,
            mime_type=f.mime_type,
            is_folder=f.is_folder,
            supported=not f.is_folder and f.filename is not None,
            size=f.size,
            modified_time=f.modified_time,
        )
        for f in children
    ]
    items.sort(key=lambda i: (not i.is_folder, i.name.lower()))
    return items


ImportState = Literal["queued", "downloading", "imported", "unchanged", "skipped", "failed"]
_INTERRUPTED = "The import was interrupted. Import the file again."
_RECONNECT = "Google Drive access has ended. Reconnect Drive and import the file again."


def _import(
    file_id: str,
    state: ImportState,
    *,
    name: str | None = None,
    reason: str | None = None,
    document_id: uuid.UUID | None = None,
) -> GdriveImportOut:
    return GdriveImportOut(
        file_id=file_id,
        name=name,
        state=state,
        reason=reason,
        document_id=document_id,
        updated_at=datetime.now(UTC),
    )


def _failure_reason(exc: Exception) -> str:
    """NFR-ING-04: Google's own error text may hold file details, so only its status is shown."""
    if isinstance(exc, DriveNotFoundError):
        return "The file was not found in Google Drive."
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status is not None:
        return f"Google Drive refused the download (status {status})."
    return f"The file could not be imported ({type(exc).__name__}). Try again."


async def request_import(
    repo: GdriveRepository,
    enqueuer: SyncEnqueuer,
    imports: ImportLog,
    admin: CurrentUser,
    file_ids: list[str],
    access: DocumentAccess,
) -> None:
    ids = list(dict.fromkeys(f.strip() for f in file_ids))
    if not ids or any(not valid_drive_id(f) for f in ids):
        raise NotFoundError("drive file")
    await _active(repo, admin.tenant_id)
    await repo.rollback()  # read-only
    before = [i for i in await imports.all(admin.tenant_id) if i.file_id in ids]
    # Noted before the job exists, so a fast worker is never overwritten with `queued`.
    await imports.put(admin.tenant_id, [_import(f, "queued") for f in ids])
    try:
        queued = await enqueuer.enqueue_import(admin.tenant_id, ids, access)
    except Exception:
        reason = "The import could not be queued. Try again."
        await imports.put(admin.tenant_id, [_import(f, "failed", reason=reason) for f in ids])
        raise
    if not queued:
        await imports.put(admin.tenant_id, before)
    event("gdrive_import_requested", user_id=admin.id, tenant_id=admin.tenant_id, files=len(ids))


async def list_imports(imports: ImportLog, admin: CurrentUser) -> list[GdriveImportOut]:
    """FR-ING-19: imports of the last day, newest first."""
    lost_before = datetime.now(UTC) - IMPORT_LOST_AFTER
    items = [
        i.model_copy(update={"state": "failed", "reason": _INTERRUPTED})
        if i.state == "downloading" and i.updated_at < lost_before
        else i
        for i in await imports.all(admin.tenant_id)
    ]
    return sorted(items, key=lambda i: i.updated_at, reverse=True)


@dataclass
class SyncDeps:
    repo: GdriveRepository
    store: ObjectStore
    enqueuer: Enqueuer
    cipher: TokenCipher
    drive_factory: DriveClientFactory
    max_bytes: int


async def _walk(drive: DriveClient, root: str, result: SyncResult) -> list[DriveFile]:
    """D-0056: every non-folder file under `root`, recursively, each file once. A failing
    subfolder is counted and skipped; the root failing raises."""
    files: dict[str, DriveFile] = {}
    seen = {root}
    level = [root]
    for _ in range(MAX_DEPTH):
        nxt: list[str] = []
        for folder_id in level:
            try:
                children = await drive.children(folder_id)
            except TokenRevokedError:
                raise
            except Exception as exc:
                if folder_id == root:
                    raise
                log.warning("gdrive_subfolder_failed", extra={"error": type(exc).__name__})
                result.failed += 1
                continue
            for child in children:
                if child.is_folder:
                    if child.id not in seen:
                        seen.add(child.id)
                        nxt.append(child.id)
                else:
                    files.setdefault(child.id, child)
        if not nxt:
            return list(files.values())
        level = nxt
    log.warning("gdrive_walk_truncated", extra={"max_depth": MAX_DEPTH})
    return list(files.values())


async def _token_live(repo: GdriveRepository, tenant_id: uuid.UUID, token: bytes) -> bool:
    current = await repo.connection(tenant_id)
    return (
        current is not None
        and current.status == ConnectionStatus.ACTIVE.value
        and current.encrypted_refresh_token == token
    )


@dataclass(frozen=True)
class FileOutcome:
    kind: Literal["created", "updated", "unchanged", "skipped"]
    reason: str | None = None
    document_id: uuid.UUID | None = None

    def count(self, result: SyncResult) -> None:
        setattr(result, self.kind, getattr(result, self.kind) + 1)


async def _sync_file(
    deps: SyncDeps,
    drive: DriveClient,
    tenant_id: uuid.UUID,
    owner_id: uuid.UUID,
    file: DriveFile,
    access: DocumentAccess,
) -> FileOutcome:
    """`access` applies to a new document only; an existing one keeps its own (FR-ACC-15
    is the way to change it)."""
    filename = file.filename
    if filename is None:
        return FileOutcome("skipped", "This file type cannot be imported.")
    too_large = f"The file is too large (limit {deps.max_bytes // (1024 * 1024)} MB)."
    if file.size is not None and file.size > deps.max_bytes:
        return FileOutcome("skipped", too_large)
    repo = deps.repo
    document = await repo.drive_document_for_update(tenant_id, file.id)
    latest = None
    if document is not None:
        if document.deleted_at is not None:
            # BR-ING-04: an Admin deleted it in the platform; Drive does not bring it back.
            await repo.rollback()
            return FileOutcome(
                "unchanged", "It was deleted here before, so Drive does not bring it back."
            )
        existing_id = document.id  # L-0014
        versions = await repo.versions(tenant_id, [document.id])
        latest = max(versions, key=lambda v: v.version, default=None)
        if latest is not None and latest.source_revision == file.revision:
            await repo.rollback()
            return FileOutcome("unchanged", document_id=existing_id)
    # Release the row lock while downloading; re-taken below before numbering.
    await repo.rollback()
    with tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES) as raw:
        spool = cast(BinaryIO, raw)
        try:
            await drive.download(file, spool, deps.max_bytes)
            spool.seek(0)
            upload = validate_upload(filename, spool, deps.max_bytes)
        except DriveFileTooLargeError:
            return FileOutcome("skipped", too_large)
        except UploadRejectedError as exc:
            return FileOutcome("skipped", exc.reason)
        spool.seek(0)
        document = await repo.drive_document_for_update(tenant_id, file.id)
        created = document is None
        if document is None:
            document = Document(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                title=file.name[:500] or filename,
                source=Source.GDRIVE,
                source_ref=file.id,
                department_ids=list(access.department_ids),
                classification=access.classification.value,
                category_id=access.category_id,
                created_by=owner_id,
            )
            await repo.add_document(document)
            number = 1
        else:
            versions = await repo.versions(tenant_id, [document.id])
            latest = max(versions, key=lambda v: v.version, default=None)
            if latest is not None and latest.sha256 == upload.sha256:
                # BR-ING-02: same bytes (e.g. only Drive metadata changed): no new version,
                # but remember the marker so the next sync skips the download.
                latest.source_revision = file.revision
                existing_id = document.id
                await repo.commit()
                return FileOutcome("unchanged", document_id=existing_id)
            number = latest.version + 1 if latest else 1
        version = await store_version(
            repo,
            deps.store,
            tenant_id,
            document.id,
            number,
            upload,
            spool,
            file.revision,
            uploaded_by=owner_id,
        )
    event("document_synced", tenant_id=tenant_id, document_id=document.id, version_id=version.id)
    await enqueue(deps.enqueuer, version.id)
    return FileOutcome("created" if created else "updated", document_id=document.id)


async def sync_tenant(deps: SyncDeps, tenant_id: uuid.UUID) -> SyncResult | None:
    """FR-ING-14: new Drive files → documents, changed → new version, unchanged skipped;
    Drive deletions ignored (BR-ING-04). None when the tenant has no active connection."""
    repo = deps.repo
    try:
        connection = await _active(repo, tenant_id)
    except ConnectorUnavailableError:
        await repo.rollback()
        return None
    folders = await repo.folders(tenant_id)
    # Copy before rollback: rollback expires ORM rows (L-0014).
    folder_ids = [(f.id, f.folder_id) for f in folders]
    folder_access = {
        f.id: DocumentAccess(
            department_ids=list(f.department_ids),
            classification=Classification(f.classification),
            category_id=f.category_id,
        )
        for f in folders
    }
    token, owner_id = connection.encrypted_refresh_token, connection.created_by
    await repo.rollback()  # no transaction held across Drive calls
    result = SyncResult()
    try:
        drive = deps.drive_factory(deps.cipher.decrypt(token))
        for row_id, folder_id in folder_ids:
            # Disconnect, reconnect or folder removal mid-sync stops work with this token.
            live = await _token_live(repo, tenant_id, token)
            still = await repo.folder(tenant_id, row_id)
            await repo.rollback()
            if not live:
                break
            if still is None:
                continue
            try:
                files = await _walk(drive, folder_id, result)
            except TokenRevokedError:
                raise
            except Exception as exc:
                # 404, 403, 5xx, network: count it; the stamp below stops 5-minute re-polls.
                log.warning(
                    "gdrive_folder_failed",
                    extra={"folder_row_id": str(row_id), "error": type(exc).__name__},
                )
                result.failed += 1
                files = []
            for i, file in enumerate(files):
                if i and i % LIVENESS_EVERY == 0:
                    alive = await _token_live(repo, tenant_id, token)
                    await repo.rollback()
                    if not alive:
                        break
                try:
                    outcome = await _sync_file(
                        deps, drive, tenant_id, owner_id, file, folder_access[row_id]
                    )
                    outcome.count(result)
                except TokenRevokedError:
                    raise
                except Exception as exc:
                    await repo.rollback()
                    log.warning(
                        "gdrive_file_failed",
                        extra={"file_id": file.id, "error": type(exc).__name__},
                    )
                    result.failed += 1
            folder = await repo.folder(tenant_id, row_id)
            if folder is not None:
                # Stamped on failure too, so a broken folder waits GDRIVE_POLL_MINUTES.
                folder.last_synced_at = datetime.now(UTC)
                await repo.commit()
    except TokenRevokedError:
        await repo.rollback()
        current = await repo.connection(tenant_id)
        # Only revoke the token that failed: an Admin may have reconnected meanwhile.
        if current is not None and current.encrypted_refresh_token == token:
            await _mark_revoked(repo, current)
        else:
            await repo.rollback()
    # D-0056: skipped/failed counts are visible to operators (ids and counts only).
    counts = {
        f"files_{k}": v for k, v in result.model_dump().items()
    }  # `created` is a LogRecord key
    event("gdrive_sync_completed", tenant_id=tenant_id, **counts)
    return result


def _import_state(outcome: FileOutcome) -> ImportState:
    if outcome.kind in ("created", "updated"):
        return "imported"
    if outcome.document_id is None:
        return "skipped"  # nothing to show, also for a document deleted here (BR-ING-04)
    return "unchanged"


async def import_files(
    deps: SyncDeps,
    imports: ImportLog,
    tenant_id: uuid.UUID,
    file_ids: list[str],
    access: DocumentAccess,
) -> SyncResult | None:
    """D-0060: import files picked in the browser through the sync path (FR-ING-14), noting how
    each one ends (FR-ING-19). None when the tenant has no active connection."""
    repo = deps.repo
    open_ids = dict.fromkeys(file_ids)

    async def note(file_id: str, state: ImportState, **fields: Any) -> None:
        if state != "downloading":
            open_ids.pop(file_id, None)
        await imports.put(tenant_id, [_import(file_id, state, **fields)])

    async def fail_open(reason: str) -> None:
        await imports.put(tenant_id, [_import(f, "failed", reason=reason) for f in open_ids])

    try:
        connection = await _active(repo, tenant_id)
    except ConnectorUnavailableError:
        await repo.rollback()
        await fail_open(_RECONNECT)
        return None
    token, owner_id = connection.encrypted_refresh_token, connection.created_by
    await repo.rollback()
    result = SyncResult()
    try:
        drive = deps.drive_factory(deps.cipher.decrypt(token))
        for file_id in file_ids:
            name: str | None = None
            try:
                await note(file_id, "downloading")
                file = await drive.file(file_id)
                name = file.name[:500]
                await note(file_id, "downloading", name=name)
                outcome = await _sync_file(deps, drive, tenant_id, owner_id, file, access)
                outcome.count(result)
                await note(
                    file_id,
                    _import_state(outcome),
                    name=name,
                    reason=outcome.reason,
                    document_id=outcome.document_id,
                )
            except TokenRevokedError:
                raise
            except Exception as exc:
                await repo.rollback()
                log.warning(
                    "gdrive_import_failed", extra={"file_id": file_id, "error": type(exc).__name__}
                )
                result.failed += 1
                await note(file_id, "failed", name=name, reason=_failure_reason(exc))
    except TokenRevokedError:
        await repo.rollback()
        current = await repo.connection(tenant_id)
        if current is not None and current.encrypted_refresh_token == token:
            await _mark_revoked(repo, current)
        else:
            await repo.rollback()
        await fail_open(_RECONNECT)
    except BaseException:
        # The job runs once (max_tries=1): a stopped worker or a timeout ends it for good.
        await fail_open(_INTERRUPTED)
        raise
    counts = {f"files_{k}": v for k, v in result.model_dump().items()}
    event("gdrive_import_completed", tenant_id=tenant_id, **counts)
    return result
