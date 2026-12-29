#!/usr/bin/env python3
"""Ingest a folder of documents into one department and wait until each is searchable, with the
app's own upload, parse and index code and full tracing. Runs the jobs itself, one document at a
time, instead of the worker: it holds the document's index lock from creation until it is
indexed, so a worker started with other settings (for example a cloud LLM) cannot take it.
A file whose name the department already has is skipped, so an interrupted run can be started
again. The app takes no new version with the same content, so to parse unchanged files again use
--again (a second copy beside the old one) or --replace (the old copies are deleted once the new
one is searchable).
Usage, from backend/; the two variables keep all text on this machine:
  LLM_PROVIDER=local COHERE_API_KEY= uv run --env-file ../.env \
    python ../scripts/ingest-folder.py DIR --department "Retail Banking" [--only NAME ...]
"""

import argparse
import asyncio
import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, os.getcwd())

from arq import Retry, create_pool  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker  # noqa: E402

import app.worker as worker  # noqa: E402
from app.core.jobs import document_lock  # noqa: E402
from app.core.queue import redis_settings  # noqa: E402
from app.modules.access.models import Department  # noqa: E402
from app.modules.access.schemas import Classification  # noqa: E402
from app.modules.access.service import AccessService, sql_repo_factory  # noqa: E402
from app.modules.auth.models import User  # noqa: E402
from app.modules.auth.schemas import CurrentUser  # noqa: E402
from app.modules.chunking import jobs as chunking_jobs  # noqa: E402
from app.modules.chunking.indexer import RetryLater, index_document  # noqa: E402
from app.modules.ingestion import service  # noqa: E402
from app.modules.ingestion.jobs import ingest_version  # noqa: E402
from app.modules.ingestion.models import Document, DocumentVersion  # noqa: E402
from app.modules.ingestion.repository import SqlIngestionRepository  # noqa: E402
from app.modules.ingestion.schemas import DocumentAccess  # noqa: E402
from app.modules.ingestion.validation import MIME_BY_EXT, validate_upload  # noqa: E402
from app.modules.tables.service import ArqTablesNotifier  # noqa: E402

TRIES = 8


class NoQueue:
    """The script runs the job itself."""

    async def enqueue_ingest(self, version_id: uuid.UUID) -> None:
        return None


async def again(run, what):
    for n in range(TRIES):
        try:
            return await run()
        except (Retry, RetryLater) as exc:
            wait = getattr(exc, "defer_s", None) or (getattr(exc, "defer_score", None) or 0) / 1000
            print(f"  {what}: retry {n + 1} in {wait:.0f} s", flush=True)
            await asyncio.sleep(wait)
    raise RuntimeError(f"{what} did not finish in {TRIES} tries")


async def ingest(ctx, admin, access, path):
    settings, engine = worker._settings, ctx["db_engine"]
    started = time.perf_counter()
    with path.open("rb") as file:
        upload = validate_upload(path.name, file, settings.ingest_max_bytes)
        async with AsyncSession(engine, expire_on_commit=False) as session:
            repo = SqlIngestionRepository(session)
            made = await service.upload_document(
                repo, ctx["object_store"], NoQueue(), admin, None, upload, file, access
            )
    async with document_lock(engine, "chunk-index", str(made.document_id)):
        status = await again(lambda: ingest_version(ctx, str(made.version_id)), "parse")
        parsed = time.perf_counter()
        result = "not indexed"
        if status == "ready":

            async def index():
                async with AsyncSession(engine, expire_on_commit=False) as session:
                    deps = chunking_jobs._deps(ctx, session)
                    return await index_document(deps, admin.tenant_id, made.document_id)

            result = await again(index, "index")
    done = time.perf_counter()
    print(
        f"{path.name}: {status}, {result}; parse {parsed - started:.0f} s, "
        f"index {done - parsed:.0f} s; document {made.document_id}",
        flush=True,
    )
    return result == "indexed"


async def remove(ctx, admin, document_id):
    """Delete an old copy as the app does, and take its chunks out of the index now."""
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        repo = SqlIngestionRepository(session)
        await service.delete_document(repo, admin, document_id, ctx["index_notifier"])
        deps = chunking_jobs._deps(ctx, session)
        result = await again(lambda: index_document(deps, admin.tenant_id, document_id), "remove")
    print(f"  old copy {document_id}: {result}", flush=True)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--department", required=True)
    ap.add_argument("--classification", default="public", choices=[c.value for c in Classification])
    ap.add_argument("--only", nargs="*", help="file names, in this order")
    ap.add_argument("--again", action="store_true", help="ingest files that are already there")
    ap.add_argument("--replace", action="store_true", help="--again, then delete the old copies")
    args = ap.parse_args()
    settings = worker._settings
    print(f"LLM provider: {settings.llm_provider}; tracing: {bool(settings.langfuse_public_key)}")
    names = args.only or sorted(p.name for p in args.folder.iterdir())
    paths = [args.folder / n for n in names if Path(n).suffix.lower() in MIME_BY_EXT]
    paths = [p for p in paths if p.name != "SOURCES.md"]

    pool = await create_pool(redis_settings(settings))
    ctx = {"redis": pool}
    ok = True
    try:
        await worker.startup(ctx)

        async def redis():
            return pool

        ctx["index_notifier"] = ArqTablesNotifier(redis)  # indexing is done here
        tenant = settings.default_tenant_id
        async with AsyncSession(ctx["db_engine"]) as session:
            user = await session.scalar(
                select(User).where(User.role == "admin", User.is_active, User.tenant_id == tenant)
            )
            dept = await session.scalar(
                select(Department.id).where(
                    Department.name == args.department, Department.tenant_id == tenant
                )
            )
            rows = await session.execute(
                select(DocumentVersion.filename, Document.id)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(Document.deleted_at.is_(None), Document.department_ids.contains([dept]))
            )
            have = {}
            for name, document_id in rows:
                have.setdefault(name, set()).add(document_id)
        if user is None or dept is None:
            sys.exit("no active admin, or no such department")
        admin = CurrentUser(
            id=user.id,
            email=user.email,
            role=user.role,
            tenant_id=user.tenant_id,
            must_change_password=False,
        )
        access = DocumentAccess(
            department_ids=[dept], classification=Classification(args.classification)
        )
        sessions = async_sessionmaker(ctx["db_engine"], expire_on_commit=False)
        # Only the permission check is used; a refusal stops the script either way.
        rights = AccessService(sql_repo_factory(sessions), None, None, None)
        await rights.can_tag(admin, access.department_ids, access.classification)
        for path in paths:
            old = have.get(path.name, set())
            if old and not (args.again or args.replace):
                print(f"{path.name}: already there, skipped", flush=True)
                continue
            try:
                done = await ingest(ctx, admin, access, path)
                ok = done and ok
                if done and args.replace:
                    for document_id in old:
                        await remove(ctx, admin, document_id)
            except Exception as exc:  # noqa: BLE001  # one bad file must not stop the rest
                ok = False
                print(f"{path.name}: FAILED {type(exc).__name__}: {exc}", flush=True)
    finally:
        await worker.shutdown(ctx)
        await pool.aclose()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
