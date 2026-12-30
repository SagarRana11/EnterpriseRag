"""AC-ING-10, FR-ING-13, FR-ING-14, FR-ING-15, BR-ING-04, NFR-ING-04, D-0056: Drive connector
with fake Google clients (no network)."""

import io
import logging
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.core.config import Settings
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion import connectors, jobs
from app.modules.ingestion.gdrive import DriveFile, TokenCipher, TokenRevokedError, valid_drive_id
from app.modules.ingestion.imports import RedisImportLog
from app.modules.ingestion.models import (
    ConnectionStatus,
    GdriveConnection,
    GdriveFolder,
    Source,
    VersionStatus,
)
from app.modules.ingestion.schemas import GdriveImportOut
from app.modules.ingestion.service import ConflictError, NotFoundError
from tests.unit.auth_fakes import sync
from tests.unit.ingestion_fakes import (
    ACCESS,
    FakeDrive,
    FakeEnqueuer,
    FakeGdriveRepo,
    FakeOAuth,
    FakeObjectStore,
    FakeRedisHash,
    FakeStates,
    FakeSyncEnqueuer,
    drive_file,
)

KEY = Fernet.generate_key().decode()
TENANT = uuid.uuid4()
ACCESS_JSON = ACCESS.model_dump(mode="json")
ADMIN = CurrentUser(
    id=uuid.uuid4(),
    tenant_id=TENANT,
    email="admin@example.com",
    role="admin",
    must_change_password=False,
)
ROOT = "rootFolder1"
GDOC = "application/vnd.google-apps.document"


def _docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<w:document/>")
    return buf.getvalue()


class World:
    def __init__(self) -> None:
        self.repo = FakeGdriveRepo()
        self.store = FakeObjectStore()
        self.queue = FakeEnqueuer()
        self.drive = FakeDrive()
        self.cipher = TokenCipher(KEY)
        self.tokens: list[str] = []
        self.redis = FakeRedisHash()
        self.imports = RedisImportLog(self.redis)
        self.drive.folder_node(ROOT)

    def connect(self, tenant: uuid.UUID = TENANT) -> GdriveConnection:
        c = GdriveConnection(
            id=uuid.uuid4(),
            tenant_id=tenant,
            encrypted_refresh_token=self.cipher.encrypt("refresh-secret-token"),
            account_email="admin@drive.example",
            status=ConnectionStatus.ACTIVE.value,
            created_by=ADMIN.id,
        )
        self.repo.connections[tenant] = c
        f = GdriveFolder(
            id=uuid.uuid4(),
            tenant_id=tenant,
            connection_id=c.id,
            folder_id=ROOT,
            name="Root",
            department_ids=list(ACCESS.department_ids),
            classification="internal",
        )
        self.repo.folder_rows[f.id] = f
        return c

    def factory(self, token: str) -> FakeDrive:
        self.tokens.append(token)
        return self.drive

    def deps(self, max_bytes: int = 1000) -> connectors.SyncDeps:
        return connectors.SyncDeps(
            repo=self.repo,
            store=self.store,
            enqueuer=self.queue,
            cipher=self.cipher,
            drive_factory=self.factory,
            max_bytes=max_bytes,
        )

    def add(self, parent: str, file: DriveFile, content: bytes) -> None:
        self.drive.put(parent, file, content)

    async def sync(self, tenant: uuid.UUID = TENANT, **kw: Any) -> Any:
        return await connectors.sync_tenant(self.deps(**kw), tenant)

    def versions(self, file_id: str) -> list[Any]:
        doc = next(d for d in self.repo.documents.values() if d.source_ref == file_id)
        return sorted(
            (v for v in self.repo.versions_by_id.values() if v.document_id == doc.id),
            key=lambda v: v.version,
        )


@pytest.fixture
def w() -> World:
    return World()


@sync
async def test_ac_ing_10_new_files_create_documents_recursively(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    sub = w.drive.folder_node("sub1", "Sub")
    w.add(ROOT, sub, b"")
    w.add("sub1", drive_file("f2", "b.md", b"# beta"), b"# beta")

    result = await w.sync()

    assert (result.created, result.updated, result.unchanged) == (2, 0, 0)
    docs = list(w.repo.documents.values())
    assert {d.source_ref for d in docs} == {"f1", "f2"}
    assert all(d.source == Source.GDRIVE and d.created_by == ADMIN.id for d in docs)
    v = w.versions("f1")[0]
    assert (v.version, v.status, v.source_revision) == (1, VersionStatus.PENDING, v.source_revision)
    assert v.source_revision == drive_file("f1", "a.txt", b"alpha").md5
    assert w.store.objects[v.object_key][0] == b"alpha"
    assert len(w.queue.jobs) == 2
    assert w.tokens == ["refresh-secret-token"]  # decrypted for the client only
    assert all(f.last_synced_at is not None for f in w.repo.folder_rows.values())


@sync
async def test_ac_pii_13_files_get_the_category_of_their_folder(w: World) -> None:
    w.connect()
    category = uuid.uuid4()
    next(iter(w.repo.folder_rows.values())).category_id = category
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await w.sync()
    assert [d.category_id for d in w.repo.documents.values()] == [category]


@sync
async def test_ac_ing_10_unchanged_files_skipped_without_download(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await w.sync()
    w.drive.downloads.clear()

    result = await w.sync()

    assert (result.created, result.updated, result.unchanged) == (0, 0, 1)
    assert w.drive.downloads == []
    assert len(w.versions("f1")) == 1


@sync
async def test_ac_ing_10_changed_file_creates_new_version(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await w.sync()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha v2"), b"alpha v2")

    result = await w.sync()

    assert result.updated == 1
    vs = w.versions("f1")
    assert [v.version for v in vs] == [1, 2]
    assert w.store.objects[vs[1].object_key][0] == b"alpha v2"
    assert len(w.queue.jobs) == 2


@sync
async def test_ac_ing_10_same_bytes_new_marker_makes_no_version(w: World) -> None:
    # BR-ING-02: Google-native file touched in Drive but exported bytes identical.
    w.connect()
    data = _docx()
    w.add(ROOT, drive_file("g1", "Plan", mime=GDOC, modified="2026-12-01T00:00:00Z"), data)
    await w.sync()
    w.add(ROOT, drive_file("g1", "Plan", mime=GDOC, modified="2026-12-02T00:00:00Z"), data)

    result = await w.sync()

    assert result.unchanged == 1
    vs = w.versions("g1")
    assert len(vs) == 1
    assert vs[0].source_revision == "2026-12-02T00:00:00Z"
    assert vs[0].filename == "Plan.docx"


@sync
async def test_ac_ing_10_unsupported_and_oversize_skipped(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("p1", "photo.png", b"\x89PNG", mime="image/png"), b"\x89PNG")
    w.add(ROOT, drive_file("big", "big.txt", b"x" * 2000), b"x" * 2000)
    w.add(ROOT, drive_file("bad", "fake.pdf", b"not a pdf"), b"not a pdf")

    result = await w.sync(max_bytes=1000)

    assert (result.created, result.skipped) == (0, 3)
    assert w.repo.documents == {}
    assert w.store.objects == {}
    assert "p1" not in w.drive.downloads and "big" not in w.drive.downloads


@sync
async def test_br_ing_04_drive_deletion_is_ignored(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await w.sync()
    w.drive.tree[ROOT] = []  # deleted/trashed in Drive

    await w.sync()

    doc = next(iter(w.repo.documents.values()))
    assert doc.deleted_at is None
    assert len(w.versions("f1")) == 1


@sync
async def test_br_ing_04_admin_deleted_document_not_recreated(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await w.sync()
    doc = next(iter(w.repo.documents.values()))
    doc.deleted_at = datetime.now(UTC)
    w.add(ROOT, drive_file("f1", "a.txt", b"changed"), b"changed")

    result = await w.sync()

    assert result.created == result.updated == 0
    assert len(w.repo.documents) == 1
    assert len(w.versions("f1")) == 1


@sync
async def test_d_0056_revoked_token_marks_connection_and_logs_event(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    c = w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    w.drive.revoked = True

    with caplog.at_level(logging.INFO, logger="security"):
        await w.sync()

    assert c.status == ConnectionStatus.REVOKED.value
    assert any(r.getMessage() == "gdrive_token_revoked" for r in caplog.records)
    assert await w.sync() is None  # no sync until an Admin reconnects
    assert await w.repo.tenants_due_for_sync(datetime.now(UTC)) == []


@sync
async def test_nfr_ing_01_sync_is_tenant_scoped(w: World) -> None:
    other = uuid.uuid4()
    w.connect(TENANT)
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")

    assert await w.sync(other) is None
    assert w.repo.documents == {}


@sync
async def test_fr_ing_14_missing_folder_counted_failed(w: World) -> None:
    w.connect()
    del w.drive.tree[ROOT]

    result = await w.sync()

    assert result.failed == 1
    assert all(f.last_synced_at is not None for f in w.repo.folder_rows.values())


# --- OAuth (FR-ING-13, D-0056) ---


@sync
async def test_fr_ing_13_oauth_state_is_one_time_and_token_encrypted(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    states, oauth = FakeStates(), FakeOAuth()
    url = await connectors.authorization_url(states, oauth, ADMIN)
    state = url.split("state=")[1]
    (key,) = states.data
    assert states.ttls[key] == 600
    assert states.data[key]["tenant_id"] == str(TENANT)

    with caplog.at_level(logging.DEBUG):
        await connectors.complete_oauth(w.repo, states, oauth, w.cipher, state, "code-1")

    c = w.repo.connections[TENANT]
    assert b"refresh-secret-token" not in c.encrypted_refresh_token
    assert w.cipher.decrypt(c.encrypted_refresh_token) == "refresh-secret-token"
    assert (c.account_email, c.created_by, c.status) == (
        "admin@drive.example",
        ADMIN.id,
        ConnectionStatus.ACTIVE.value,
    )
    assert oauth.exchanged[0][1]  # PKCE verifier passed through
    assert any(r.getMessage() == "gdrive_connected" for r in caplog.records)
    assert "refresh-secret-token" not in caplog.text  # NFR-ING-04
    with pytest.raises(connectors.InvalidStateError):
        await connectors.complete_oauth(w.repo, states, oauth, w.cipher, state, "code-1")


@sync
async def test_fr_ing_13_reconnect_reactivates_revoked_connection(w: World) -> None:
    c = w.connect()
    c.status = ConnectionStatus.REVOKED.value
    states, oauth = FakeStates(), FakeOAuth()
    state = (await connectors.authorization_url(states, oauth, ADMIN)).split("state=")[1]

    await connectors.complete_oauth(w.repo, states, oauth, w.cipher, state, "code")

    assert w.repo.connections[TENANT] is c
    assert c.status == ConnectionStatus.ACTIVE.value
    assert len(w.repo.folder_rows) == 1  # folders kept


@sync
async def test_fr_ing_13_unknown_state_rejected(w: World) -> None:
    with pytest.raises(connectors.InvalidStateError):
        await connectors.complete_oauth(w.repo, FakeStates(), FakeOAuth(), w.cipher, "nope", "c")
    assert w.repo.connections == {}


@sync
async def test_fr_ing_15_disconnect_keeps_documents(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await w.sync()

    with caplog.at_level(logging.INFO, logger="security"):
        await connectors.disconnect(w.repo, ADMIN)

    assert w.repo.connections == {} and w.repo.folder_rows == {}
    assert len(w.repo.documents) == 1
    assert any(r.getMessage() == "gdrive_disconnected" for r in caplog.records)
    with pytest.raises(NotFoundError):
        await connectors.disconnect(w.repo, ADMIN)


# --- Folders ---


@sync
async def test_fr_ing_13_add_folder_verifies_in_drive(w: World) -> None:
    w.connect()
    w.drive.folder_node("newFolder")

    out = await connectors.add_folder(w.repo, w.cipher, w.factory, ADMIN, " newFolder ", ACCESS)

    assert (out.folder_id, out.name) == ("newFolder", "name-newFolder")
    with pytest.raises(ConflictError):
        await connectors.add_folder(w.repo, w.cipher, w.factory, ADMIN, "newFolder", ACCESS)
    with pytest.raises(NotFoundError):
        await connectors.add_folder(w.repo, w.cipher, w.factory, ADMIN, "absent", ACCESS)
    with pytest.raises(NotFoundError):
        await connectors.add_folder(w.repo, w.cipher, w.factory, ADMIN, "x' or '1'='1", ACCESS)


@sync
async def test_fr_ing_13_add_folder_needs_active_connection(w: World) -> None:
    with pytest.raises(connectors.ConnectorUnavailableError):
        await connectors.add_folder(w.repo, w.cipher, w.factory, ADMIN, ROOT, ACCESS)


@sync
async def test_fr_ing_14_request_sync_enqueues_for_tenant(w: World) -> None:
    q = FakeSyncEnqueuer()
    with pytest.raises(connectors.ConnectorUnavailableError):
        await connectors.request_sync(w.repo, q, ADMIN)
    w.connect()
    await connectors.request_sync(w.repo, q, ADMIN)
    assert q.tenants == [TENANT]


# --- Worker jobs ---


def _settings(enabled: bool = True) -> Settings:
    s = Settings.model_construct(
        gdrive_client_id="c" if enabled else None,
        gdrive_client_secret=SecretStr("s") if enabled else None,
        gdrive_redirect_uri="http://x/cb" if enabled else None,
        gdrive_token_key=None,
        gdrive_poll_minutes=30,
        ingest_max_bytes=1000,
    )
    return s


@sync
async def test_fr_ing_14_poll_enqueues_only_due_active_tenants(w: World) -> None:
    w.connect(TENANT)
    fresh = uuid.uuid4()
    w.connect(fresh)
    for f in w.repo.folder_rows.values():
        if f.tenant_id == fresh:
            f.last_synced_at = datetime.now(UTC) - timedelta(minutes=5)
    redis = AsyncMock()
    ctx: dict[str, Any] = {"settings": _settings(), "redis": redis}

    assert await jobs.gdrive_poll(ctx, w.repo) == 1

    redis.enqueue_job.assert_awaited_once_with(
        connectors.SYNC_JOB, str(TENANT), _job_id=f"gdrive-sync:{TENANT}"
    )


@sync
async def test_fr_ing_14_sync_job_runs_and_enqueues_ingest(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    redis = AsyncMock()
    ctx: dict[str, Any] = {
        "settings": _settings(),
        "redis": redis,
        "object_store": w.store,
        "gdrive_cipher": w.cipher,
        "drive_factory": w.factory,
    }

    out = await jobs.gdrive_sync(ctx, str(TENANT), w.repo)

    assert isinstance(out, dict) and out["created"] == 1
    (vid,) = list(w.repo.versions_by_id)
    redis.enqueue_job.assert_awaited_once_with("ingest_version", str(vid), _job_id=f"ingest:{vid}")


@sync
async def test_fr_ing_14_jobs_noop_when_drive_disabled(w: World) -> None:
    ctx: dict[str, Any] = {"settings": _settings(enabled=False)}
    assert await jobs.gdrive_sync(ctx, str(TENANT), w.repo) == "disabled"
    assert await jobs.gdrive_poll(ctx, w.repo) == 0


# --- Adapter helpers ---


@pytest.mark.parametrize(
    ("name", "mime", "expected"),
    [
        ("Plan", GDOC, "Plan.docx"),
        ("Sheet", "application/vnd.google-apps.spreadsheet", "Sheet.xlsx"),
        ("Deck", "application/vnd.google-apps.presentation", "Deck.pptx"),
        ("r.PDF", "application/pdf", "r.PDF"),
        ("photo.png", "image/png", None),
        ("noext", "text/plain", None),
        ("Form", "application/vnd.google-apps.form", None),
    ],
)
def test_fr_ing_14_drive_file_names(name: str, mime: str, expected: str | None) -> None:
    assert DriveFile("i", name, mime, None, None, "t").filename == expected


def test_d_0056_revision_prefers_md5() -> None:
    assert DriveFile("i", "a", "text/plain", 1, "m", "t").revision == "m"
    assert DriveFile("i", "a", GDOC, None, None, "t").revision == "t"


def test_fr_ing_13_cipher_wrong_key_is_revoked() -> None:
    data = TokenCipher(KEY).encrypt("tok")
    with pytest.raises(TokenRevokedError):
        TokenCipher(Fernet.generate_key().decode()).decrypt(data)


@pytest.mark.parametrize(("value", "ok"), [("1AbC_-9", True), ("a'b", False), ("", False)])
def test_fr_ing_13_drive_id_allowlist(value: str, ok: bool) -> None:
    assert valid_drive_id(value) is ok


class _FlakyDrive(FakeDrive):
    async def children(self, folder_id: str) -> list[DriveFile]:
        raise RuntimeError("HttpError 503")


@sync
async def test_fr_ing_14_folder_error_counted_and_stamped(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    w.connect()
    w.drive = _FlakyDrive()

    with caplog.at_level(logging.INFO, logger="security"):
        result = await w.sync()

    assert result.failed == 1
    # Stamped so the poll waits GDRIVE_POLL_MINUTES instead of retrying every 5 minutes.
    assert all(f.last_synced_at is not None for f in w.repo.folder_rows.values())
    assert any(r.getMessage() == "gdrive_sync_completed" for r in caplog.records)


class _DisconnectingDrive(FakeDrive):
    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world

    async def children(self, folder_id: str) -> list[DriveFile]:
        self.world.repo.connections.clear()  # Admin disconnects mid-sync
        return await super().children(folder_id)


@sync
async def test_fr_ing_15_disconnect_mid_sync_stops_next_folders(w: World) -> None:
    w.connect()
    c = w.repo.connections[TENANT]
    second = GdriveFolder(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        connection_id=c.id,
        folder_id="second",
        name="S",
        department_ids=list(ACCESS.department_ids),
        classification="internal",
    )
    w.repo.folder_rows[second.id] = second
    drive = _DisconnectingDrive(w)
    drive.folder_node(ROOT)
    drive.folder_node("second")
    drive.put("second", drive_file("s1", "s.txt", b"s"), b"s")
    w.drive = drive

    await w.sync()

    assert all(d.source_ref != "s1" for d in w.repo.documents.values())


class _ReconnectThenRevokeDrive(FakeDrive):
    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world

    async def children(self, folder_id: str) -> list[DriveFile]:
        c = self.world.repo.connections[TENANT]
        c.encrypted_refresh_token = self.world.cipher.encrypt("new-token")  # Admin reconnected
        self.revoked = True  # old token now refused
        return await super().children(folder_id)


@sync
async def test_d_0056_stale_token_failure_keeps_fresh_reconnect_active(w: World) -> None:
    c = w.connect()
    drive = _ReconnectThenRevokeDrive(w)
    drive.folder_node(ROOT)
    w.drive = drive

    await w.sync()

    assert c.status == ConnectionStatus.ACTIVE.value


class _PartlyBrokenDrive(FakeDrive):
    async def children(self, folder_id: str) -> list[DriveFile]:
        if folder_id == "broken":
            raise RuntimeError("HttpError 403")
        return await super().children(folder_id)


@sync
async def test_fr_ing_14_broken_subfolder_keeps_reachable_files(w: World) -> None:
    w.connect()
    drive = _PartlyBrokenDrive()
    drive.folder_node(ROOT)
    drive.put(ROOT, drive.folder_node("broken"))
    drive.put(ROOT, drive_file("f1", "a.txt", b"alpha"), b"alpha")
    w.drive = drive

    result = await w.sync()

    assert (result.created, result.failed) == (1, 1)


@sync
async def test_d_0060_browse_lists_folders_first_with_supported_flag(w: World) -> None:
    w.connect()
    w.add(ROOT, drive_file("f1", "b.txt", b"x"), b"x")
    w.add(ROOT, drive_file("p1", "a.png", b"x", mime="image/png"), b"x")
    w.add(ROOT, w.drive.folder_node("sub1", "Zeta"), b"")

    items = await connectors.browse(w.repo, w.cipher, w.factory, ADMIN, ROOT)

    assert [(i.id, i.is_folder, i.supported) for i in items] == [
        ("sub1", True, False),
        ("p1", False, False),
        ("f1", False, True),
    ]


@sync
async def test_d_0060_browse_errors(w: World) -> None:
    with pytest.raises(connectors.ConnectorUnavailableError):
        await connectors.browse(w.repo, w.cipher, w.factory, ADMIN, ROOT)
    w.connect()
    with pytest.raises(NotFoundError):
        await connectors.browse(w.repo, w.cipher, w.factory, ADMIN, "missing")
    with pytest.raises(NotFoundError):
        await connectors.browse(w.repo, w.cipher, w.factory, ADMIN, "bad id'")
    w.drive.revoked = True
    with pytest.raises(connectors.ConnectorUnavailableError):
        await connectors.browse(w.repo, w.cipher, w.factory, ADMIN, ROOT)
    assert w.repo.connections[TENANT].status == ConnectionStatus.REVOKED.value


@sync
async def test_d_0060_request_import_enqueues_deduped_ids(w: World) -> None:
    q = FakeSyncEnqueuer()
    with pytest.raises(connectors.ConnectorUnavailableError):
        await connectors.request_import(w.repo, q, w.imports, ADMIN, ["f1"], ACCESS)
    w.connect()
    with pytest.raises(NotFoundError):
        await connectors.request_import(w.repo, q, w.imports, ADMIN, ["bad id'"], ACCESS)
    await connectors.request_import(w.repo, q, w.imports, ADMIN, ["f1", "f2", "f1"], ACCESS)
    assert q.imports == [(TENANT, ["f1", "f2"])]


@sync
async def test_d_0060_import_files_through_sync_path(w: World) -> None:
    w.connect()
    w.add("elsewhere", drive_file("f1", "a.txt", b"alpha"), b"alpha")
    w.add("elsewhere", drive_file("p1", "a.png", b"x", mime="image/png"), b"x")
    w.add("elsewhere", w.drive.folder_node("sub1"), b"")

    result = await connectors.import_files(
        w.deps(), w.imports, TENANT, ["f1", "p1", "sub1", "nope"], ACCESS
    )

    assert result is not None
    assert (result.created, result.skipped, result.failed) == (1, 2, 1)
    assert {d.source_ref for d in w.repo.documents.values()} == {"f1"}
    assert len(w.queue.jobs) == 1
    again = await connectors.import_files(w.deps(), w.imports, TENANT, ["f1"], ACCESS)
    assert again is not None and again.unchanged == 1


@sync
async def test_d_0060_import_job(w: World) -> None:
    w.connect()
    w.add("elsewhere", drive_file("f1", "a.txt", b"alpha"), b"alpha")
    ctx = {
        "settings": _settings(),
        "object_store": w.store,
        "redis": AsyncMock(),
        "gdrive_cipher": w.cipher,
        "drive_factory": w.factory,
    }
    out = await jobs.gdrive_import(ctx, str(TENANT), ["f1"], ACCESS_JSON, repo=w.repo)
    assert isinstance(out, dict) and out["created"] == 1
    assert (
        await jobs.gdrive_import(ctx, str(uuid.uuid4()), ["f1"], ACCESS_JSON, repo=w.repo)
        == "not_connected"
    )
    ctx["settings"] = _settings(enabled=False)
    assert (
        await jobs.gdrive_import(ctx, str(TENANT), ["f1"], ACCESS_JSON, repo=w.repo) == "disabled"
    )


async def _states(w: World) -> dict[str, tuple[str, str | None]]:
    out = await connectors.list_imports(w.imports, ADMIN)
    return {i.file_id: (i.state, i.reason) for i in out}


@sync
async def test_fr_ing_19_each_picked_file_reports_its_outcome(w: World) -> None:
    w.connect()
    w.add("x", drive_file("ok", "a.txt", b"alpha"), b"alpha")
    w.add("x", drive_file("png", "a.png", b"x", mime="image/png"), b"x")
    w.add("x", drive_file("big", "b.txt", b"b" * 2000), b"b" * 2000)
    w.add("x", drive_file("fake", "c.pdf", b"not a pdf"), b"not a pdf")
    ids = ["ok", "png", "big", "fake", "gone"]

    await connectors.request_import(w.repo, FakeSyncEnqueuer(), w.imports, ADMIN, ids, ACCESS)
    assert set((await _states(w)).values()) == {("queued", None)}
    await connectors.import_files(w.deps(), w.imports, TENANT, ids, ACCESS)

    states = await _states(w)
    assert states["ok"] == ("imported", None)
    assert states["png"] == ("skipped", "This file type cannot be imported.")
    assert states["big"][0] == "skipped" and "too large" in str(states["big"][1])
    assert states["fake"] == ("skipped", "file content does not match its type")
    assert states["gone"] == ("failed", "The file was not found in Google Drive.")
    rows = {i.file_id: i for i in await connectors.list_imports(w.imports, ADMIN)}
    assert rows["ok"].name == "a.txt"
    assert rows["ok"].document_id == next(iter(w.repo.documents))


@sync
async def test_fr_ing_19_import_of_a_deleted_document_says_so(w: World) -> None:
    w.connect()
    w.add("x", drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await connectors.import_files(w.deps(), w.imports, TENANT, ["f1"], ACCESS)
    next(iter(w.repo.documents.values())).deleted_at = datetime.now(UTC)
    await connectors.import_files(w.deps(), w.imports, TENANT, ["f1"], ACCESS)
    state, reason = (await _states(w))["f1"]
    assert state == "skipped" and "deleted" in str(reason)


@sync
async def test_fr_ing_19_revoked_or_missing_connection_fails_every_file(w: World) -> None:
    await connectors.import_files(w.deps(), w.imports, TENANT, ["f1"], ACCESS)
    assert (await _states(w))["f1"][0] == "failed"
    w.connect()
    w.drive.revoked = True
    await connectors.import_files(w.deps(), w.imports, TENANT, ["f2", "f3"], ACCESS)
    states = await _states(w)
    assert states["f2"][0] == states["f3"][0] == "failed"
    assert "Reconnect" in str(states["f3"][1])


@sync
async def test_fr_ing_19_repeated_pick_keeps_the_running_state(w: World) -> None:
    w.connect()
    w.add("x", drive_file("f1", "a.txt", b"alpha"), b"alpha")
    await connectors.import_files(w.deps(), w.imports, TENANT, ["f1"], ACCESS)
    q = FakeSyncEnqueuer()
    q.accept = False  # the same job is still in the queue
    await connectors.request_import(w.repo, q, w.imports, ADMIN, ["f1"], ACCESS)
    assert (await _states(w))["f1"][0] == "imported"


@sync
async def test_fr_ing_19_lost_download_is_reported_failed_and_tenants_apart(w: World) -> None:
    old = datetime.now(UTC) - timedelta(hours=1)
    await w.imports.put(
        TENANT,
        [GdriveImportOut(file_id="f1", name="a.txt", state="downloading", updated_at=old)],
    )
    assert (await _states(w))["f1"][0] == "failed"
    other = ADMIN.model_copy(update={"tenant_id": uuid.uuid4()})
    assert await connectors.list_imports(w.imports, other) == []
