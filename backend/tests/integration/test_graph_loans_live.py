"""AC-GRF-09, NFR-GRF-04: link questions over the real loans documents, extracted by the local
model into real Neo4j. Three links are document codes, two depend on the model."""

import asyncio
import time
from pathlib import Path

import pytest
import tiktoken

from app.core.config import load_settings
from app.modules.chunking.chunker import chunk_document
from app.modules.graphrag.indexer import GraphDeps, index_graph
from app.modules.graphrag.jobs import extract_llm
from app.modules.graphrag.repository import SqlGraphRepository
from app.modules.ingestion.parsing import DoclingParser
from tests.integration.tables_live import scope
from tests.integration.test_auth_schema_live import migrated  # noqa: F401
from tests.integration.test_graph_live import LOANS, world

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated")]

DOCS = Path(__file__).parents[3] / "docs" / "loans-credit"
FILES = [
    "LC-POL-001_Retail_Credit_Policy_v4.1.docx",
    "LC-POL-009_Collateral_Valuation_Policy.pdf",
    "LC-PRC-007_Collections_and_Recovery_Procedure.pdf",
    "LC-SOP-011_Loan_Restructuring_SOP.docx",
    "LC-BRD-2026-Q3_Credit_Committee_Pack.pptx",
]
QUESTIONS = [
    ("Which documents refer to the Collateral Valuation Policy?", {"LC-POL-001"}),
    ("Which procedure depends on the Loan Restructuring SOP?", {"LC-PRC-007"}),
    ("What refers to memo LC-MEM-2026-22?", {"LC-BRD-2026-Q3"}),
    ("What does the Credit Committee approve?", {"LC-POL-001", "LC-PRC-007"}),
    ("What is the Area Collections Manager responsible for?", {"LC-PRC-007"}),
]


def test_ac_grf_09_link_questions_with_the_local_model() -> None:
    if load_settings().llm_provider != "local":
        pytest.skip("runs on the local provider")
    encoder = tiktoken.get_encoding("cl100k_base")

    async def go() -> int:
        async with world() as w:
            llm, parser, chunks, spent = extract_llm(w.settings), DoclingParser(), 0, 0.0
            await w.switch(LOANS, True)
            try:
                for name in FILES:
                    parsed = await parser.parse((DOCS / name).read_bytes(), name)
                    texts = [c.text for c in chunk_document(parsed, encoder, 512, 64)]
                    doc = w.put(name, *texts)
                    start = time.perf_counter()
                    async with w.sessions() as s:
                        deps = GraphDeps(
                            SqlGraphRepository(s), w.reader, w.chunks, w.store, llm, 100, 400
                        )
                        assert await index_graph(deps, w.tenant, doc) == "indexed"
                    spent, chunks = spent + time.perf_counter() - start, chunks + len(texts)
                    print(name, len(texts), "failed", (await w.state(doc)).chunks_failed)  # noqa: T201
            finally:
                await llm.aclose()
            print(f"{chunks} chunks, {spent / chunks:.1f} s per chunk")  # noqa: T201
            print(sorted(await w.graph()))  # noqa: T201
            good = 0
            for question, expected in QUESTIONS:
                hits = await w.query().answer(w.tenant, question, scope(LOANS))
                names = [h.citation.filename for h in hits]
                ok = any(n.startswith(tuple(expected)) for n in names)
                good += ok
                print("PASS" if ok else "FAIL", question, names)  # noqa: T201
                print("\n".join(h.text.partition("\n\n")[0] for h in hits))  # noqa: T201
            return good

    assert asyncio.run(go()) >= 4
