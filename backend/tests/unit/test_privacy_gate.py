"""FR-PII-12, AC-PII-12, FR-PII-31: the review step inside the ingest pipeline."""

import uuid
from collections.abc import Sequence
from dataclasses import replace

import pytest

from app.modules.ingestion import jobs, service
from app.modules.ingestion.gate import review_version
from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.pipeline import process_version
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement, ReviewVersion
from app.modules.ingestion.storage import original_key, parsed_key
from tests.unit.auth_fakes import TENANT, sync
from tests.unit.privacy_fakes import FakeVersions, World
from tests.unit.test_ingestion_pipeline import ADMIN, INJECTION, Env

S = VersionStatus


class _Rows(FakeVersions):
    """Reads the pipeline's own rows, as the real adapter does."""

    def __init__(self, env: Env) -> None:
        super().__init__()
        self._repo = env.repo

    async def many(
        self, tenant_id: uuid.UUID, version_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, ReviewVersion]:
        out = {}
        for i in version_ids:
            v = self._repo.versions_by_id[i]
            d = self._repo.documents[v.document_id]
            if d.deleted_at is None:
                out[i] = review_version(d, v)
        return out


def _env(enabled: bool = True) -> tuple[Env, World]:
    env, w = Env(), World(enabled=enabled)
    w.versions = w.service._versions = _Rows(env)
    env.deps = replace(env.deps, gate=w.service)
    env.parser.result = ParsedDocument(
        page_count=1,
        elements=[ParsedElement(kind="text", text="Asha Rao wrote", page=1, section=[])],
    )
    return env, w


@sync
async def test_fr_pii_12_nothing_is_indexed_or_stored_before_the_approval() -> None:
    env, w = _env()
    doc, vid = await env.upload()
    assert await process_version(env.deps, vid) == S.AWAITING_REVIEW
    assert env.active(doc) is None
    assert parsed_key(TENANT, doc, 1) not in env.store.objects
    v = env.repo.versions_by_id[vid]
    assert (v.needs_review, v.reviewed, v.pii_entities) == (True, False, [])
    assert w.review_of(vid).state == "uploader_review"


@sync
async def test_fr_pii_31_with_the_switch_off_nothing_changes() -> None:
    env, w = _env(enabled=False)
    doc, vid = await env.upload()
    assert await process_version(env.deps, vid) == S.READY
    assert env.active(doc) == vid and w.tables.rows == {}
    assert not env.repo.versions_by_id[vid].needs_review


@sync
async def test_an_evaluation_error_in_the_ingest_job_is_retried_with_nothing_stored() -> None:
    env, w = _env()
    doc, vid = await env.upload()
    w.versions.switches["save_copy"] = 1
    with pytest.raises(Exception):  # noqa: B017
        await process_version(env.deps, vid)
    assert env.status(vid) != S.AWAITING_REVIEW and env.active(doc) is None
    assert parsed_key(TENANT, doc, 1) not in env.store.objects


@sync
async def test_ac_pii_12_quarantine_comes_before_the_review() -> None:
    env, w = _env()
    env.parser.result = INJECTION
    doc, vid = await env.upload()
    assert await process_version(env.deps, vid) == S.QUARANTINED
    assert w.tables.rows == {} and list(w.versions.copies) == [(doc, 1)]
    out = await service.decide_quarantine(
        env.repo, env.store, ADMIN, doc, vid, approve=True, gate=w.service
    )
    assert out.status == "awaiting_review" and env.active(doc) is None
    assert w.review_of(vid).state == "evaluating"


@sync
async def test_ac_pii_12_reject_in_quarantine_deletes_the_copy() -> None:
    env, w = _env()
    env.parser.result = INJECTION
    doc, vid = await env.upload()
    await process_version(env.deps, vid)
    await service.decide_quarantine(
        env.repo, env.store, ADMIN, doc, vid, approve=False, gate=w.service
    )
    assert w.versions.copies == {} and env.status(vid) == S.REJECTED


@sync
async def test_a_version_held_with_the_switch_on_still_waits_after_it_was_turned_off() -> None:
    env, w = _env()
    env.parser.result = INJECTION
    doc, vid = await env.upload()
    await process_version(env.deps, vid)
    off = World(enabled=False)
    out = await service.decide_quarantine(
        env.repo, env.store, ADMIN, doc, vid, approve=True, gate=off.service
    )
    assert out.status == "awaiting_review" and env.active(doc) is None


@sync
async def test_fr_pii_20_the_malware_sweep_leaves_originals_rejected_in_review() -> None:
    from datetime import UTC, datetime

    from tests.unit.test_ingestion_pipeline import FakeRedis

    env, _ = _env()
    doc, vid = await env.upload()
    await process_version(env.deps, vid)
    env.repo.versions_by_id[vid].status = S.REJECTED
    plan = await jobs.plan_sweep(env.repo, datetime.now(UTC))
    result = await jobs.run_sweep(plan, FakeRedis(), env.store)
    assert result["rejected_deleted"] == 0
    assert original_key(TENANT, doc, 1) in env.store.objects


@sync
async def test_br_pii_07_deleting_the_document_deletes_the_copy() -> None:
    env, w = _env()
    doc, vid = await env.upload()
    await process_version(env.deps, vid)
    assert w.versions.copies
    await service.delete_document(env.repo, ADMIN, doc, gate=w.service)
    assert w.versions.copies == {} and w.review_of(vid).state == "rejected"


@sync
async def test_a_waiting_version_cannot_be_retried() -> None:
    env, _ = _env()
    doc, vid = await env.upload()
    await process_version(env.deps, vid)
    with pytest.raises(service.ConflictError):
        await service.retry_version(env.repo, env.queue, ADMIN, doc, vid)


@sync
async def test_the_document_shows_its_review_to_people_who_open_it() -> None:
    env, w = _env()
    doc, vid = await env.upload()
    await process_version(env.deps, vid)
    out = await service.get_document(env.repo, ADMIN, doc, gate=w.service)
    assert out.versions[0].status == "awaiting_review"
    review = out.versions[0].review
    assert review is not None and review.review_id == w.review_of(vid).id
    checks = {c.name: c.result for c in out.versions[0].checks}
    assert checks["pii"] == "pending" and checks["prompt_injection"] == "passed"
    assert "Asha" not in out.model_dump_json()
    assert uuid.UUID(str(review.review_id))
