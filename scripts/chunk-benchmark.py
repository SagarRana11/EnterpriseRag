#!/usr/bin/env python3
"""Compare chunking strategies on ingested documents (spec 020, FR-OPS-09). Read-only: chunks
are made and searched in memory from the stored parsed output; nothing is written to Qdrant.

Search is the app's first stage (dense + BM25, RRF), before the reranker, so recall@20 is what
the reranker would get to work with. Every variant uses the heading path as its context, not
the LLM note. Usage, from backend/ (documents of the golden set must be ingested):
  uv run --env-file ../.env python ../scripts/chunk-benchmark.py [--json OUT] [--only NAME ...]
"""

import argparse
import asyncio
import json
import math
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402
import tiktoken  # noqa: E402

from app.core.ai.embedding import EmbeddingUnavailable, OpenAIEmbedder  # noqa: E402
from app.core.ai.sparse import FastEmbedBm25  # noqa: E402
from app.core.config import load_settings  # noqa: E402
from app.core.db import create_engine  # noqa: E402
from app.modules.chunking.children import split_children  # noqa: E402
from app.modules.chunking.chunker import Chunk, chunk_document  # noqa: E402
from app.modules.chunking.contextualizer import heading_context  # noqa: E402
from app.modules.chunking.semantic import semantic_breaks  # noqa: E402
from app.modules.evaluation.service import DEFAULT_GOLDEN  # noqa: E402
from app.modules.ingestion.schemas import ParsedDocument  # noqa: E402
from app.modules.ingestion.service import IngestionReader  # noqa: E402

KS = (1, 5, 8, 20)
PREFETCH = 50
RRF_K = 60


@dataclass(frozen=True)
class Variant:
    name: str
    tokens: int = 512
    overlap: int = 64
    min_section: int = 100
    semantic: float | None = None
    child: int | None = None
    structure: bool = True


VARIANTS = [
    Variant("current (512/64)"),
    Variant("256/32", tokens=256, overlap=32),
    Variant("384/48", tokens=384, overlap=48),
    Variant("768/96", tokens=768, overlap=96),
    Variant("1024/128", tokens=1024, overlap=128),
    Variant("512, no overlap", overlap=0),
    Variant("512/64, no section merge", min_section=0),
    Variant("512/64, no structure", structure=False),
    Variant("semantic 0.35", semantic=0.35),
    Variant("semantic 0.50", semantic=0.50),
    Variant("parent 1024, child 128", tokens=1024, child=128),
    Variant("parent 512, child 128", child=128),
]


class CachedEmbedder:
    """The same text is embedded once, whatever variant asks."""

    def __init__(self, inner):
        self.inner, self.cache, self.new = inner, {}, 0

    async def _embed(self, part, tries=4):
        """A busy local model can miss the request timeout; one miss must not lose the run."""
        for n in range(tries):
            try:
                return await self.inner.embed(part)
            except EmbeddingUnavailable:
                if n == tries - 1:
                    raise
                await asyncio.sleep(5 * 2**n)

    async def __call__(self, texts, batch=8):
        todo = [t for t in dict.fromkeys(texts) if t not in self.cache]
        self.new += len(todo)
        for i in range(0, len(todo), batch):
            part = todo[i : i + batch]
            for t, v in zip(part, await self._embed(part), strict=True):
                v = np.asarray(v, dtype=np.float32)
                self.cache[t] = v / (np.linalg.norm(v) or 1)
        return np.stack([self.cache[t] for t in texts])


def norm(s):
    s = re.sub(r"[*`\\]", "", s.replace("\u2019", "'").replace("&amp;", "&"))
    return re.sub(r"\s+", " ", s).strip().lower()


def holds(ev, text):
    """All required strings in the chunk; for a table row, in one row of it."""
    parts = [norm(a) for a in ev["all"]]
    units = [x for x in text.split("\n") if x.lstrip().startswith("|")] if ev["row"] else [text]
    return any(all(p in norm(u) for p in parts) for u in units)


async def corpus(settings, codes):
    """Active parsed output of the golden set's documents: (code, title, parsed)."""
    engine = create_engine(settings)
    try:
        reader = IngestionReader(engine, settings)
        out = {}
        for ref in await reader.list_ready_versions(settings.default_tenant_id, None, 500):
            doc = await reader.get_active_parsed(settings.default_tenant_id, ref.document_id)
            if doc is None:
                continue
            for code in codes:
                if doc.title.startswith(code) or doc.filename.startswith(code):
                    out[code] = (doc.title, doc.parsed)
        return out
    finally:
        await engine.dispose()


async def chunks_of(v, title, parsed, tokenizer, embed):
    """(text to index, text the answer model would get) per chunk."""
    breaks = frozenset()
    if v.semantic is not None:
        texts = [e.text or " " for e in parsed.elements]
        breaks = semantic_breaks(parsed.elements, (await embed(texts)).tolist(), v.semantic)
    if not v.structure:
        whole = "\n\n".join(e.text for e in parsed.elements)
        el = parsed.elements[0].model_copy(update={"kind": "text", "text": whole, "section": []})
        parsed = ParsedDocument.model_validate({**parsed.model_dump(), "elements": [el]})
    parents = chunk_document(parsed, tokenizer, v.tokens, v.overlap, v.min_section, breaks)
    pairs: list[tuple[int, Chunk]] = list(enumerate(parents))
    if v.child is not None:
        pairs = split_children(parents, tokenizer, v.child)
    return [(f"{heading_context(title, c)}\n\n{c.text}", (title, i), parents[i].text) for i, c in pairs]


def ranked(order):
    return {int(i): r for r, i in enumerate(order[:PREFETCH])}


async def measure(v, docs, questions, tokenizer, embed, sparse):
    index, owner = [], []
    for code, (title, parsed) in docs.items():
        for text, parent, answer in await chunks_of(v, title, parsed, tokenizer, embed):
            index.append((text, (code, *parent), answer))
            owner.append(code)
    dense = await embed([t for t, _, _ in index])
    vectors = await sparse.encode_documents([t for t, _, _ in index])
    df = Counter(i for s in vectors for i in s.indices)
    idf = {i: math.log(1 + (len(index) - n + 0.5) / (n + 0.5)) for i, n in df.items()}
    bags = [dict(zip(s.indices, s.values, strict=True)) for s in vectors]

    rows = {}
    for q in questions:
        qv = (await embed([q["question"]]))[0]
        qs = await sparse.encode_query(q["question"])
        lexical = np.array([sum(b.get(i, 0) * idf.get(i, 0) for i in qs.indices) for b in bags])
        a = ranked(np.argsort(-(dense @ qv), kind="stable"))
        b = ranked([i for i in np.argsort(-lexical, kind="stable") if lexical[i] > 0])
        score = {
            i: sum(1 / (RRF_K + r[i] + 1) for r in (a, b) if i in r) for i in {**a, **b}
        }
        hits, seen = [], set()
        for i in sorted(score, key=lambda i: (-score[i], i)):
            if index[i][1] not in seen:  # children of one parent are one hit
                seen.add(index[i][1])
                hits.append(i)
        main = [e for e in q["evidence"] if e["grade"] == 3]
        cover = [
            {n for n, e in enumerate(main) if e["doc"] == owner[i] and holds(e, index[i][2])}
            for i in hits[: max(KS)]
        ]
        row = {f"recall@{k}": len(set().union(*cover[:k])) / len(main) for k in KS}
        row["mrr"] = next((1 / (n + 1) for n, c in enumerate(cover) if c), 0.0)
        row["tokens@8"] = sum(len(tokenizer.encode(index[i][2])) for i in hits[:8])
        rows[q["id"]] = row
    return len(index), rows


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path)
    ap.add_argument("--only", nargs="*", help="variant names; the current one always runs")
    args = ap.parse_args()
    settings = load_settings()
    golden = [json.loads(x) for x in DEFAULT_GOLDEN.read_text().splitlines() if x.strip()]
    golden = [q for q in golden if any(e["grade"] == 3 for e in q["evidence"])]
    docs = await corpus(settings, {e["doc"] for q in golden for e in q["evidence"]})
    questions = [q for q in golden if all(e["doc"] in docs for e in q["evidence"])]
    print(f"{len(docs)} documents, {len(questions)} of {len(golden)} answerable questions")
    if not questions:
        return 1
    tokenizer = tiktoken.get_encoding("cl100k_base")
    embed, sparse = CachedEmbedder(OpenAIEmbedder(settings)), FastEmbedBm25()
    picked = [v for n, v in enumerate(VARIANTS) if n == 0 or not args.only or v.name in args.only]
    metrics = [*(f"recall@{k}" for k in KS), "mrr", "tokens@8"]
    print(f"\n| variant | chunks | {' | '.join(metrics)} | better / worse (MRR) | s |")
    print("|---" * (len(metrics) + 4) + "|")
    out, base = {}, None
    for v in picked:
        t = time.perf_counter()
        n, rows = await measure(v, docs, questions, tokenizer, embed, sparse)
        base = base or rows
        mean = {m: sum(r[m] for r in rows.values()) / len(rows) for m in metrics}
        up = sum(rows[q]["mrr"] > base[q]["mrr"] for q in rows)
        down = sum(rows[q]["mrr"] < base[q]["mrr"] for q in rows)
        cells = [f"{mean[m]:.0f}" if m == "tokens@8" else f"{mean[m]:.3f}" for m in metrics]
        took = time.perf_counter() - t
        print(f"| {v.name} | {n} | {' | '.join(cells)} | {up} / {down} | {took:.0f} |", flush=True)
        out[v.name] = {"chunks": n, "mean": mean, "questions": rows}
    if args.json:
        args.json.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
