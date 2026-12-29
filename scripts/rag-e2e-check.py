#!/usr/bin/env python3
"""End-to-end check of one department's ingested documents: parsing, chunking, retrieval and,
with --answers, the agent's answers. It compares what is stored with the original files and with
a golden set. Exit code 1 when a limit below is missed. Everything it asks is traced in Langfuse
(session `rag-e2e-...`). It writes nothing, except that --answers imports the golden set and
stores an evaluation run, which then shows on the Evaluation page.

Usage, from backend/; the two variables keep all text on this machine:
  LLM_PROVIDER=local COHERE_API_KEY= uv run --env-file ../.env python ../scripts/rag-e2e-check.py \
    ../docs/retail-banking-real ../docs/evaluation/retail-banking/retail-banking-golden.jsonl \
    --department "Retail Banking" [--stages parse chunk retrieval] [--answers] [--json OUT]
"""

import argparse
import asyncio
import json
import os
import re
import sys
import time
import unicodedata
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, os.getcwd())

import tiktoken  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

import app.worker as worker  # noqa: E402
from app.core import tracing  # noqa: E402
from app.core.db import create_engine  # noqa: E402
from app.modules.access.models import Department  # noqa: E402
from app.modules.access.schemas import Classification, Scope, ScopeEntry  # noqa: E402
from app.modules.auth.models import User  # noqa: E402
from app.modules.chunking.models import ChunkIndexState  # noqa: E402
from app.modules.chunking.service import ChunkReader, QdrantIndexSearch  # noqa: E402
from app.modules.chunking.vectorstore import QdrantStore  # noqa: E402
from app.modules.evaluation import service as evaluation  # noqa: E402
from app.modules.evaluation.repository import SqlEvaluationRepository  # noqa: E402
from app.modules.evaluation.runner import execute_run  # noqa: E402
from app.modules.ingestion.service import IngestionReader  # noqa: E402
from app.modules.retrieval.schemas import SearchFilters  # noqa: E402
from app.modules.retrieval.service import SearchParams, SearchService  # noqa: E402

# Limits. A document below them lost content; a set below them does not find its answers.
PARSE_WORDS = 0.90  # distinct words of the original that are in the parsed text
CHUNK_WORDS = 0.99  # distinct words of the parsed text that are in some chunk
RECALL_AT_8 = 0.80  # golden evidence among the passages the answer model gets
KS = (1, 3, 8)


def norm(text):
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'").replace("&amp;", "&")
    return re.sub(r"\s+", " ", re.sub(r"[*`\\]", "", text)).strip().lower()


def words(text):
    return set(re.findall(r"[a-z]{4,}|\d[\d,.]*\d", norm(text)))


def source_pages(path):
    """Text of the original by an independent reader, one entry per page (one for the rest)."""
    kind = path.suffix.lower()
    if kind == ".pdf":
        import pypdfium2

        pdf = pypdfium2.PdfDocument(path)
        return [page.get_textpage().get_text_range() for page in pdf]
    if kind == ".docx":
        import docx

        doc = docx.Document(str(path))
        cells = [c.text for t in doc.tables for r in t.rows for c in r.cells]
        return ["\n".join([*(p.text for p in doc.paragraphs), *cells])]
    if kind == ".xlsx":
        import openpyxl

        book = openpyxl.load_workbook(path, data_only=True)
        cells = (c for s in book for r in s.iter_rows() for c in r if c.value is not None)
        # As Excel shows it, which is what the parser stores: 0.4449 is "44.49%".
        return [
            " ".join(
                f"{c.value:.2%}"
                if c.number_format == "0.00%" and isinstance(c.value, float)
                else str(c.value)
                for c in cells
            )
        ]
    if kind in {".html", ".htm"}:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(path.read_bytes(), "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        return [soup.get_text(" ")]
    return [path.read_text(errors="ignore")]


def heading(title, *columns):
    print(f"\n## {title}")
    line(*columns)
    line(*("---" for _ in columns))


def line(*cells):
    print(f"| {' | '.join(str(c) for c in cells)} |")


def share(part, whole):
    return len(part & whole) / len(whole) if whole else 1.0


def holds(evidence, text):
    body = norm(text)
    return all(norm(s) in body for s in evidence["all"])


async def load(settings, engine, store, department):
    """filename -> (parsed document, chunk payloads, chunk count in the index state)."""
    reader, tenant, out = IngestionReader(engine, settings), settings.default_tenant_id, {}
    async with AsyncSession(engine) as session:
        dept = await session.scalar(
            select(Department.id).where(
                Department.name == department, Department.tenant_id == tenant
            )
        )
        states = {s.document_id: s for s in await session.scalars(select(ChunkIndexState))}
    for ref in await reader.list_ready_versions(tenant, None, 500):
        if dept not in ref.department_ids:
            continue
        doc = await reader.get_active_parsed(tenant, ref.document_id)
        state = states.get(ref.document_id)
        if doc is None or state is None or state.indexed_version_id != ref.version_id:
            continue
        found = await store.payloads(tenant, ref.document_id, ref.version_id)
        out[doc.filename] = (doc, sorted(found, key=lambda c: c.chunk_index), state.chunk_count)
    return dept, out


def check_parsing(folder, docs):
    heading("Parsing", "document", "pages", "words kept", "scanned pages read", "result")
    rows = {}
    for name, (doc, _, _) in sorted(docs.items()):
        pages = source_pages(folder / name)
        have = words(doc.parsed.text)
        kept = share(have, words(" ".join(pages)))
        scans = [n for n, text in enumerate(pages, 1) if len(text.split()) < 5]
        read = {e.page for e in doc.parsed.elements if len(e.text.split()) >= 5}
        done = sum(n in read for n in scans)
        ok = kept >= PARSE_WORDS and done >= 0.9 * len(scans)
        rows[name] = {"words_kept": kept, "scans": len(scans), "scans_read": done, "ok": ok}
        line(name, len(pages), f"{kept:.1%}", f"{done}/{len(scans)}", "ok" if ok else "FAIL")
    return rows


def check_chunks(docs, golden, limit):
    heading("Chunking", "document", "chunks", "largest", "over limit", "words kept", "result")
    enc, rows = tiktoken.get_encoding("cl100k_base"), {}
    for name, (doc, chunks, count) in sorted(docs.items()):
        sizes = [len(enc.encode(c.text, disallowed_special=())) for c in chunks]
        kept = share(words(" ".join(c.text for c in chunks)), words(doc.parsed.text))
        order = [c.chunk_index for c in chunks] == list(range(len(chunks)))
        over = sum(s > limit for s in sizes)
        ok = bool(chunks) and count == len(chunks) and order and kept >= CHUNK_WORDS and not over
        ok = ok and all(c.context.strip() for c in chunks)
        rows[name] = {
            "chunks": len(chunks),
            "largest": max(sizes, default=0),
            "over": over,
            "words_kept": kept,
            "ok": ok,
        }
        line(name, len(chunks), max(sizes, default=0), over, f"{kept:.1%}", "ok" if ok else "FAIL")
    lost = []
    for q in golden:
        for ev in q["evidence"]:
            own = [c for n, (_, cs, _) in docs.items() if n.startswith(ev["doc"]) for c in cs]
            if not any(holds(ev, c.text) for c in own):
                lost.append(f"{q['id']} ({q['type']}): {ev['doc']} {ev['all']}")
    print(f"\nEvidence that is in no single chunk, so no search can find it: {len(lost)}")
    for item in lost:
        print(f"- {item}")
    return rows, lost


async def check_retrieval(settings, store, dept, golden, session):
    from app.core.ai.embedding import OpenAIEmbedder
    from app.core.ai.rerank import CohereReranker
    from app.core.ai.sparse import FastEmbedBm25
    from app.core.guardrails.pii import PresidioTextRedactor

    reranker = CohereReranker(settings)
    search = SearchService(
        embedder=OpenAIEmbedder(settings),
        sparse=FastEmbedBm25(),
        index=QdrantIndexSearch(store),
        reranker=reranker,
        redactor=PresidioTextRedactor(allow_terms=settings.pii_allow_terms.split(",")),
        params=SearchParams(
            prefetch=settings.retrieval_prefetch,
            candidates=settings.retrieval_candidates,
            final_k=settings.retrieval_final_k,
            mmr_lambda=settings.retrieval_mmr_lambda,
        ),
    )
    scope = Scope(entries=(ScopeEntry(department_id=dept, classifications=tuple(Classification)),))
    rows, degraded = [], set()
    for q in golden:
        main = [ev for ev in q["evidence"] if ev["grade"] == 3]
        if not main:
            continue
        start = time.perf_counter()
        with tracing.step(
            "e2e.retrieval", session_id=session, input={"id": q["id"], "question": q["question"]}
        ) as span:
            result = await search.search(
                settings.default_tenant_id, q["question"], SearchFilters(scope=scope)
            )
            hit = [
                {
                    i
                    for i, ev in enumerate(main)
                    if h.citation.filename.startswith(ev["doc"]) and holds(ev, h.text)
                }
                for h in result.hits
            ]
            row = {"id": q["id"], "type": q["type"], "question": q["question"]}
            for k in KS:
                row[f"recall@{k}"] = len(set().union(*hit[:k])) / len(main)
            row["mrr"] = next((1 / n for n, x in enumerate(hit, 1) if x), 0.0)
            row["ms"] = (time.perf_counter() - start) * 1000
            row["found"] = [h.citation.filename for h in result.hits]
            span.update(output={k: v for k, v in row.items() if k != "question"})
        degraded.update(result.degraded)
        rows.append(row)
    await reranker.aclose()
    metrics = [*(f"recall@{k}" for k in KS), "mrr"]
    by_type = defaultdict(list)
    for r in rows:
        by_type[r["type"]].append(r)
    heading("Retrieval", "type", "questions", *metrics)
    for name, part in [*sorted(by_type.items()), ("**all**", rows)]:
        line(name, len(part), *(f"{sum(r[m] for r in part) / len(part):.2f}" for m in metrics))
    times = sorted(r["ms"] for r in rows)
    print(f"\nMedian {times[len(times) // 2]:.0f} ms. Unavailable: {sorted(degraded) or 'none'}")
    for r in rows:
        if r["recall@8"] < 1:
            print(f"- not fully found: {r['id']} ({r['type']}) {r['question']}")
    return rows


async def check_answers(settings, engine, store, dept, path, text):
    """The same run the Evaluation page starts, but in this process."""
    ctx = {
        "db_engine": engine,
        "chunk_store": store,
        "ingestion_reader": IngestionReader(engine, settings),
        "chunk_reader": ChunkReader(engine, store),
    }
    worker._graph_startup(ctx, settings)
    worker._evaluation_startup(ctx, settings)
    tenant, items = settings.default_tenant_id, evaluation.parse_golden_jsonl(text)
    scope = Scope(entries=(ScopeEntry(department_id=dept, classifications=tuple(Classification)),))
    async with AsyncSession(engine, expire_on_commit=False) as session:
        user = await session.scalar(
            select(User.id).where(User.role == "admin", User.is_active, User.tenant_id == tenant)
        )
        repo = SqlEvaluationRepository(session)
        latest = await repo.find_set(tenant, path.stem, None)
        old = (
            [(i.item_key, i.question, i.answer) for i in await repo.items(latest.id)]
            if latest
            else None
        )
        if old != [(i.id, i.question, i.answer) for i in items]:
            await evaluation.import_golden_set(repo, tenant, path.stem, items, user)
        run = await evaluation.start_run(
            repo, tenant, user, path.stem, None, scope, "e2e check, local models"
        )
        try:
            await execute_run(repo, run, ctx["eval_agent"], ctx["eval_judge"], 1, ctx["eval_sink"])
        except Exception as exc:
            await session.rollback()
            run = await evaluation.get_run(repo, tenant, run.id)
            await evaluation.fail_run(repo, run, type(exc).__name__)
            raise
        summary = run.summary
        print(f"\n## Answers (run {run.id})\n{json.dumps(summary, indent=1)}")
    for close in ctx["eval_closers"]:
        await close()
    await ctx["graph_store"].close()
    return summary


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("golden", type=Path)
    ap.add_argument("--department", required=True)
    ap.add_argument("--stages", nargs="+", default=["parse", "chunk", "retrieval"])
    ap.add_argument(
        "--answers", action="store_true", help="also ask the agent; slow on a local LLM"
    )
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    settings = worker._settings
    tracing.configure_tracing(settings)
    text = args.golden.read_text()
    evaluation.parse_golden_jsonl(text)  # the app's own validation, with the line number
    golden = [json.loads(line) for line in text.splitlines() if line.strip()]
    engine, store = create_engine(settings), QdrantStore(settings)
    session = f"rag-e2e-{time.strftime('%Y%m%d-%H%M%S')}"
    out, ok = {}, True
    try:
        dept, docs = await load(settings, engine, store, args.department)
        docs = {n: d for n, d in docs.items() if (args.folder / n).exists()}
        need = {ev["doc"] for q in golden for ev in q["evidence"]}
        missing = sorted(c for c in need if not any(n.startswith(c) for n in docs))
        asked = [q for q in golden if not any(ev["doc"] in missing for ev in q["evidence"])]
        print(
            f"LLM {settings.llm_provider}; {len(docs)} documents indexed, {len(asked)} of "
            f"{len(golden)} questions; missing: {missing or 'none'}; Langfuse session {session}"
        )
        if not docs:
            return 1
        ok = not missing
        if "parse" in args.stages:
            out["parse"] = check_parsing(args.folder, docs)
            ok = ok and all(r["ok"] for r in out["parse"].values())
        if "chunk" in args.stages:
            out["chunk"], lost = check_chunks(docs, asked, settings.chunk_tokens)
            ok = ok and not lost and all(r["ok"] for r in out["chunk"].values())
        if "retrieval" in args.stages:
            rows = out["retrieval"] = await check_retrieval(settings, store, dept, asked, session)
            ok = ok and sum(r["recall@8"] for r in rows) / len(rows) >= RECALL_AT_8
        if args.answers:
            out["answers"] = await check_answers(settings, engine, store, dept, args.golden, text)
    finally:
        await store.close()
        await engine.dispose()
        tracing.shutdown_tracing()
    if args.json:
        args.json.write_text(json.dumps(out, indent=1))
    print(f"\nResult: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
