#!/usr/bin/env python3
"""Ask the real agent questions about the ingested golden-set documents and report outcome,
citations, level and latency (spec 008 AC-AGT-09, AC-AGT-10; spec 009 AC-AGL-07). Same wiring
as the worker's evaluation runs, so without the guardrails (D-0157). Read-only: no
conversation is stored. Usage, from backend/, with a quiet machine:
  uv run --env-file ../.env python ../scripts/agent-live-check.py simple|complex
"""

import asyncio
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.getcwd())

import app.worker as worker  # noqa: E402
from app.core.ai.embedding import OpenAIEmbedder  # noqa: E402
from app.core.db import create_engine  # noqa: E402
from app.modules.access.schemas import Classification, Scope, ScopeEntry, unassigned_id  # noqa: E402
from app.modules.agent.schemas import DoneEvent, TokenEvent, TraceEvent, TurnInput  # noqa: E402
from app.modules.chunking.service import ChunkReader  # noqa: E402
from app.modules.chunking.vectorstore import QdrantStore  # noqa: E402
from app.modules.evaluation.service import DEFAULT_GOLDEN  # noqa: E402
from app.modules.ingestion.service import IngestionReader  # noqa: E402

SIMPLE_TYPES = ("exact_id", "fact", "paraphrase", "confusable")
COMPLEX = [
    "Compare what the KYC policy and the third party risk policy each require before approval.",
    "What does rule TM-014 detect, and how does it differ from TM-031?",
    "Compare enhanced due diligence with standard due diligence for customers.",
    "Who owns risk RSK-005, and what does the suspicious activity SOP say about reporting on time?",
    "What are the steps after a sanctions match, and who decides on a true match?",
    "Compare how the fraud playbook handles error FR-4112 with how it handles account takeover.",
    "Which documents are required for beneficial ownership, and which form is signed?",
    "What changed in the board risk report this quarter, and which risks are rated highest?",
    "Compare the review frequency of high-risk vendors with that of high-risk customers.",
    "What happens to a transaction that is blocked by monitoring, and who reviews it at each level?",
]


async def main(kind: str) -> int:
    settings = worker._settings
    engine = create_engine(settings)
    store = QdrantStore(settings)
    ctx = {
        "db_engine": engine,
        "chunk_store": store,
        "ingestion_reader": IngestionReader(engine, settings),
        "chunk_reader": ChunkReader(engine, store),
    }
    worker._graph_startup(ctx, settings)
    worker._evaluation_startup(ctx, settings)
    await OpenAIEmbedder(settings).embed_query("warm up")
    tenant = settings.default_tenant_id
    refs = await ctx["ingestion_reader"].list_ready_versions(tenant, None, 500)
    departments = {d for r in refs for d in r.department_ids} - {unassigned_id(tenant)}
    scope = Scope(
        entries=tuple(
            ScopeEntry(department_id=d, classifications=tuple(Classification)) for d in departments
        )
    )
    if kind == "complex":
        questions = COMPLEX
    else:
        golden = [json.loads(x) for x in DEFAULT_GOLDEN.read_text().splitlines() if x.strip()]
        questions = [q["question"] for q in golden if q["type"] in SIMPLE_TYPES][:20]
    rows = []
    for q in questions:
        start, first, done, top, passed = time.perf_counter(), None, None, 0.0, 0
        async for ev in ctx["eval_agent"].run_turn(
            TurnInput(tenant_id=tenant, message=q, scope=scope)
        ):
            if isinstance(ev, TokenEvent) and first is None:
                first = time.perf_counter() - start
            elif isinstance(ev, TraceEvent) and ev.data.get("hits"):
                top = max(top, *(h.get("score") or 0 for h in ev.data["hits"]))
                passed = len(ev.data["hits"])
            elif isinstance(ev, DoneEvent):
                done = ev
        assert done is not None
        total = time.perf_counter() - start
        rows.append((done, first, total))
        print(
            f"{done.level} {str(done.outcome):16} cites={len(done.citations)} hits={passed} "
            f"top={top:.2f} loops={done.loops} first={first or 0:5.1f} total={total:5.1f} "
            f"{','.join(done.degraded)} | {q[:70]}",
            flush=True,
        )
    for level in ("l1", "l2"):
        own = [r for r in rows if r[0].level == level]
        if len(own) > 1:
            for name, xs in (("first", [f for _, f, _ in own if f]), ("total", [t for *_, t in own])):
                p95 = statistics.quantiles(xs, n=20, method="inclusive")[18] if len(xs) > 1 else 0
                print(f"{level} {name}: n={len(xs)} p50={statistics.median(xs):.1f} p95={p95:.1f} s")
    print(f"cited: {sum(bool(d.citations) for d, *_ in rows)}/{len(rows)}")
    await ctx["graph_store"].close()
    await engine.dispose()
    return 0


if __name__ == "__main__":
    if sys.argv[1:] not in (["simple"], ["complex"]):
        sys.exit(__doc__)
    sys.exit(asyncio.run(main(sys.argv[1])))
