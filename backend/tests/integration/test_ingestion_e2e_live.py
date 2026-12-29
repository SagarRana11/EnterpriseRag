"""AC-ING-01, FR-ING-16 end to end: Admin upload of each supported format through
`service.upload_document` (real MinIO, Postgres), the Arq job `ingest_version` (ClamAV, Docling,
Presidio), then the public read interface `IngestionReader`."""

import asyncio
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import load_settings
from app.modules.access.schemas import Classification
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion import jobs, service
from app.modules.ingestion.repository import SqlIngestionRepository
from app.modules.ingestion.schemas import DocumentAccess
from app.modules.ingestion.validation import validate_upload
from tests.integration.test_ingestion_pipeline_live import FIXTURES, _ctx, migrated, pytestmark

__all__ = ["migrated", "pytestmark"]

FORMATS = [
    "sample.pdf",
    "scanned.pdf",
    "sample.docx",
    "sample.pptx",
    "sample.xlsx",
    "sample.csv",
    "sample.html",
    "sample.md",
    "sample.txt",
]


# FR-ACC-08: every document names its departments; any id does for the ingestion path.
ACCESS = DocumentAccess(department_ids=[uuid.uuid4()], classification=Classification.INTERNAL)


class _Queue:
    def __init__(self) -> None:
        self.jobs: list[uuid.UUID] = []

    async def enqueue_ingest(self, version_id: uuid.UUID) -> None:
        self.jobs.append(version_id)


def test_ac_ing_01_each_format_reaches_ready_and_reads_back(migrated: None) -> None:
    admin = CurrentUser(
        id=uuid.uuid4(),
        email="admin@example.com",
        role="admin",
        tenant_id=uuid.uuid4(),
        must_change_password=False,
    )

    async def go() -> None:
        ctx: dict[str, Any] = await _ctx()
        store = ctx["object_store"]
        queue = _Queue()
        try:
            docs: dict[str, uuid.UUID] = {}
            async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as s:
                repo = SqlIngestionRepository(s)
                for name in FORMATS:
                    with (FIXTURES / name).open("rb") as f:
                        up = validate_upload(name, f, 50 * 1024 * 1024)
                        accepted = await service.upload_document(
                            repo, store, queue, admin, None, up, f, ACCESS
                        )
                    docs[name] = accepted.document_id

            for vid in queue.jobs:
                assert await jobs.ingest_version(ctx, str(vid)) == "ready", vid

            reader = service.IngestionReader(ctx["db_engine"], load_settings())
            for name, doc_id in docs.items():
                active = await reader.get_active_parsed(admin.tenant_id, doc_id)
                assert active is not None, name
                assert active.parsed.text.strip(), name
                assert active.filename == name and active.version == 1
            scanned = await reader.get_active_parsed(admin.tenant_id, docs["scanned.pdf"])
            assert scanned is not None and "4200" in scanned.parsed.text  # OCR (AC-ING-05)

            refs = await reader.list_ready_versions(admin.tenant_id, None)
            assert {r.document_id for r in refs} == set(docs.values())
            # NFR-ING-01: another tenant sees nothing.
            assert await reader.list_ready_versions(uuid.uuid4(), None) == []
        finally:
            await jobs.ingest_shutdown(ctx)

    asyncio.run(go())
