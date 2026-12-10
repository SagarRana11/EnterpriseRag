"""FR-ING-16, NFR-ING-01: typed read interface for chunking (milestone 4), in-memory fakes."""

import uuid
from datetime import UTC, datetime, timedelta

from app.modules.ingestion import service
from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.ingestion.storage import parsed_key
from tests.unit.auth_fakes import TENANT, sync
from tests.unit.test_ingestion_service import Env


def _parsed(text: str) -> ParsedDocument:
    return ParsedDocument(
        page_count=1,
        elements=[ParsedElement(kind="text", text=text, page=1, section=["Intro"])],
    )


async def _make_ready(env: Env, data: bytes, text: str) -> tuple[uuid.UUID, uuid.UUID]:
    """Upload, then do what the pipeline does on success: parsed.json + ready + active."""
    accepted = await env.upload(data)
    v = env.repo.versions_by_id[accepted.version_id]
    await env.store.put_bytes(
        parsed_key(TENANT, v.document_id, v.version),
        _parsed(text).model_dump_json().encode(),
        "application/json",
    )
    v.status = VersionStatus.READY
    doc = env.repo.documents[v.document_id]
    doc.active_version_id = v.id
    doc.updated_at = datetime.now(UTC)
    return v.document_id, v.id


@sync
async def test_fr_ing_16_get_active_parsed_returns_typed_output() -> None:
    env = Env()
    doc_id, version_id = await _make_ready(env, b"v1", "hello world")

    active = await service._active_parsed(env.repo, env.store, TENANT, doc_id)

    assert active is not None
    assert (active.document_id, active.version_id, active.version) == (doc_id, version_id, 1)
    assert active.mime_type == "text/plain"
    assert active.source == "upload"
    assert active.parsed.text == "hello world"
    assert active.parsed.elements[0].section == ["Intro"]


@sync
async def test_fr_ing_16_no_active_version_returns_none() -> None:
    env = Env()
    accepted = await env.upload(b"pending")
    assert await service._active_parsed(env.repo, env.store, TENANT, accepted.document_id) is None


@sync
async def test_fr_ing_16_missing_parsed_object_returns_none() -> None:
    env = Env()
    doc_id, _ = await _make_ready(env, b"v1", "x")
    env.store.objects.clear()
    assert await service._active_parsed(env.repo, env.store, TENANT, doc_id) is None


@sync
async def test_nfr_ing_01_other_tenant_and_deleted_documents_are_invisible() -> None:
    env = Env()
    doc_id, _ = await _make_ready(env, b"v1", "secret")
    other = uuid.uuid4()
    assert await service._active_parsed(env.repo, env.store, other, doc_id) is None
    assert await service._ready_versions(env.repo, other, None, 500) == []

    env.repo.documents[doc_id].deleted_at = datetime.now(UTC)
    assert await service._active_parsed(env.repo, env.store, TENANT, doc_id) is None
    assert await service._ready_versions(env.repo, TENANT, None, 500) == []


@sync
async def test_fr_ing_16_list_ready_versions_after_cursor() -> None:
    env = Env()
    first, v1 = await _make_ready(env, b"one", "a")
    await env.upload(b"not ready")  # no active version: not listed
    cutoff = datetime.now(UTC)
    env.repo.documents[first].updated_at = cutoff - timedelta(seconds=1)
    second, v2 = await _make_ready(env, b"two", "b")
    env.repo.documents[second].updated_at = cutoff + timedelta(seconds=1)

    every = await service._ready_versions(env.repo, TENANT, None, 500)
    assert [(r.document_id, r.version_id) for r in every] == [(first, v1), (second, v2)]

    cursor = (every[0].changed_at, every[0].document_id)
    recent = await service._ready_versions(env.repo, TENANT, cursor, 500)
    assert [(r.document_id, r.version_id, r.version) for r in recent] == [(second, v2, 1)]
    assert recent[0].changed_at == env.repo.documents[second].updated_at


@sync
async def test_fr_ing_16_paging_does_not_skip_rows_sharing_a_timestamp() -> None:
    env = Env()
    same = datetime.now(UTC)
    ids = []
    for i in range(3):
        doc_id, _ = await _make_ready(env, f"d{i}".encode(), "t")
        env.repo.documents[doc_id].updated_at = same
        ids.append(doc_id)

    seen: list[uuid.UUID] = []
    after = None
    while page := await service._ready_versions(env.repo, TENANT, after, 2):
        seen += [r.document_id for r in page]
        after = (page[-1].changed_at, page[-1].document_id)
    assert sorted(seen) == sorted(ids)


@sync
async def test_fr_ing_16_corrupt_parsed_json_returns_none() -> None:
    env = Env()
    doc_id, _ = await _make_ready(env, b"v1", "x")
    for key in list(env.store.objects):
        if key.endswith("parsed.json"):
            env.store.objects[key] = (b"{not json", "application/json")
    assert await service._active_parsed(env.repo, env.store, TENANT, doc_id) is None


@sync
async def test_td_0037_late_commit_is_found_by_overlap_reread() -> None:
    env = Env()
    early, v_early = await _make_ready(env, b"early", "a")
    late, v_late = await _make_ready(env, b"late", "b")
    now = datetime.now(UTC)
    env.repo.documents[late].updated_at = now
    env.repo.documents[early].updated_at = now + timedelta(seconds=1)
    first = await service._ready_versions(env.repo, TENANT, None, 500)
    cursor = (first[-1].changed_at, first[-1].document_id)
    # A transaction that started earlier commits now, with an updated_at below the cursor.
    hidden, v_hidden = await _make_ready(env, b"hidden", "c")
    env.repo.documents[hidden].updated_at = now - timedelta(seconds=5)

    assert await service._ready_versions(env.repo, TENANT, cursor, 500) == []
    again = await service._ready_versions(
        env.repo, TENANT, service.overlap_cursor(cursor, timedelta(minutes=1)), 500
    )
    assert v_hidden in {r.version_id for r in again}  # caller dedupes the rest on version_id


def test_fr_ing_16_overlap_cursor_none_and_floor() -> None:
    assert service.overlap_cursor(None, timedelta(minutes=1)) is None
    tiny = (datetime.min.replace(tzinfo=UTC) + timedelta(seconds=1), uuid.uuid4())
    assert service.overlap_cursor(tiny, timedelta(minutes=1)) is None


@sync
async def test_fr_ing_16_limit_is_clamped() -> None:
    env = Env()
    await _make_ready(env, b"one", "a")
    await _make_ready(env, b"two", "b")
    assert len(await service._ready_versions(env.repo, TENANT, None, 0)) == 1


@sync
async def test_fr_ing_16_active_version_without_parsed_read() -> None:
    env = Env()
    doc_id, version_id = await _make_ready(env, b"v1", "x")
    env.store.objects.clear()  # parsed.json gone: version still reported (spec 004)
    ref = await service._active_version(env.repo, TENANT, doc_id)
    assert ref is not None and (ref.version_id, ref.version) == (version_id, 1)
    assert await service._active_version(env.repo, uuid.uuid4(), doc_id) is None
    env.repo.documents[doc_id].deleted_at = datetime.now(UTC)
    assert await service._active_version(env.repo, TENANT, doc_id) is None
