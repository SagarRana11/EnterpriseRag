"""End to end with a real bank policy (docs/retail-banking-real): upload over HTTP, parse, chunk,
index into Qdrant and search. The embedder and the context LLM are fakes, so the hits here come
from real BM25; quality with real embeddings is measured by `scripts/rag-e2e-check.py`."""

import json
import re
import unicodedata
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.ai.rerank import RerankUnavailable
from app.core.ai.sparse import FastEmbedBm25
from app.core.guardrails.names import OnnxNameFinder
from app.core.guardrails.pii import PresidioTextRedactor
from app.modules.access.schemas import Classification, Scope, ScopeEntry
from app.modules.chunking.service import QdrantIndexSearch, index_job_id
from app.modules.ingestion import jobs
from app.modules.retrieval.schemas import SearchFilters
from app.modules.retrieval.service import SearchParams, SearchService
from tests.integration.test_auth_schema_live import _run
from tests.integration.test_chunking_e2e_live import ENC, Worker, _points
from tests.integration.test_chunking_e2e_live import stack as stack

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
DOC = ROOT / "docs/retail-banking-real/HDFC_Comprehensive_Deposit_Policy_2026.pdf"
GOLDEN = ROOT / "docs/evaluation/retail-banking/retail-banking-golden.jsonl"


class _NoReranker:
    async def rerank(self, *_: Any, **__: Any) -> Any:
        raise RerankUnavailable


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    return re.sub(r"\s+", " ", re.sub(r"[*`\\]", "", text)).lower()


def _questions() -> list[dict[str, Any]]:
    """Golden questions this one document answers alone."""
    items = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line.strip()]
    return [
        q
        for q in items
        if q["evidence"] and all(DOC.name.startswith(e["doc"]) for e in q["evidence"])
    ]


@pytest.mark.skipif(not DOC.exists(), reason="real bank documents are not in this checkout")
def test_real_policy_is_parsed_chunked_and_found(stack: tuple[TestClient, Worker]) -> None:
    client, worker = stack
    up = client.post("/documents", files={"file": (DOC.name, DOC.read_bytes())})
    assert up.status_code == 202, up.text
    doc = uuid.UUID(up.json()["document_id"])
    assert worker.job(jobs.job_id(uuid.UUID(up.json()["version_id"]))) == "ready"
    assert worker.job(index_job_id(doc)) == "indexed"

    tenant = uuid.UUID(str(_run("SELECT tenant_id FROM documents WHERE id = :d", {"d": doc})[0][0]))
    points = worker.run(_points(worker.store, tenant, doc, worker.dept))
    detail = client.get(f"/documents/{doc}").json()
    assert detail["chunk_count"] == len(points) > 20
    assert all(len(ENC.encode(p["text"])) <= worker.settings.chunk_tokens for p in points)
    assert {n for p in points for n in range(p["page_start"], p["page_end"] + 1)} >= set(
        range(3, 24)
    )  # every page after the title and contents pages

    questions = _questions()
    assert len(questions) >= 5
    for q in questions:
        for ev in q["evidence"]:
            assert any(all(_norm(s) in _norm(p["text"]) for s in ev["all"]) for p in points), q[
                "id"
            ]

    search = SearchService(
        embedder=worker.ctx["embedder"],
        sparse=FastEmbedBm25(),
        index=QdrantIndexSearch(worker.store),
        reranker=_NoReranker(),
        redactor=PresidioTextRedactor(OnnxNameFinder()),
        params=SearchParams(prefetch=50, candidates=20, final_k=8, mmr_lambda=0.7),
    )
    scope = Scope(
        entries=(ScopeEntry(department_id=worker.dept, classifications=tuple(Classification)),)
    )
    found = 0
    for q in questions:
        result = worker.run(search.search(tenant, q["question"], SearchFilters(scope=scope)))
        texts = [_norm(h.text) for h in result.hits]
        found += all(
            any(all(_norm(s) in t for s in ev["all"]) for t in texts) for ev in q["evidence"]
        )
    # Half the ranking input is a fake embedder, so this only guards against a broken path.
    assert found >= len(questions) / 2, f"{found} of {len(questions)}"
    # Another department's reader finds nothing.
    empty = uuid.uuid4()
    worker.run(worker.store.ensure_collection(empty))
    other = Scope(entries=(ScopeEntry(department_id=empty, classifications=tuple(Classification)),))
    hidden = worker.run(search.search(tenant, "nominee", SearchFilters(scope=other)))
    assert hidden.hits == []
