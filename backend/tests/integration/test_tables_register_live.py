"""AC-TSQ-09: questions about the real loan register, answered with the local model on real
Postgres. Expected figures are calculated here from the workbook, not copied from an answer.
The other loans documents are stored too, so the right table has to be found among theirs."""

import asyncio
import io
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from statistics import mean
from typing import Any

import pytest
from openpyxl import load_workbook  # type: ignore[import-untyped]

from app.core.ai.llm import OllamaLLM
from app.core.config import load_settings
from app.modules.ingestion.formulas import fill_formulas
from app.modules.ingestion.parsing import DoclingParser
from app.modules.tables.service import TableQueryService
from tests.integration.tables_live import scope
from tests.integration.test_auth_schema_live import migrated  # noqa: F401
from tests.integration.test_tables_live import LOANS, T, world

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated")]

DOCS = Path(__file__).parents[3] / "docs" / "loans-credit"
FILES = [
    "LC-REG-002_Loan_Portfolio_Register.xlsx",
    "LC-RTE-2026-11_Rate_Card.csv",
    "LC-POL-001_Retail_Credit_Policy_v4.1.docx",
    "LC-PLB-003_Underwriting_Playbook.md",
]
Row = dict[str, Any]


def _sheet(name: str) -> list[Row]:
    data = fill_formulas((DOCS / FILES[0]).read_bytes())
    rows = [r for r in load_workbook(io.BytesIO(data), data_only=True)[name].values if r[1]]
    return [dict(zip(rows[0], r, strict=True)) for r in rows[1:] if r[0] != "Total"]


def _questions() -> list[tuple[str, Callable[[], str]]]:
    b, p, top = _sheet("Branch exposure"), _sheet("Portfolio summary"), _sheet("Top 20 exposures")

    def total(rows: list[Row], col: str) -> str:
        return f"{round(sum(r[col] for r in rows), 2):g}"

    def where(rows: list[Row], **eq: str) -> list[Row]:
        return [r for r in rows if all(r[k] == v for k, v in eq.items())]

    return [
        ("What is the total exposure of the West region?",
         lambda: total(where(b, Region="West"), "Total")),
        ("Which branch has the highest home loan exposure?",
         lambda: str(max(b, key=lambda r: r["Home loan"])["Branch"])),
        ("How many branches are in the South region?",
         lambda: str(len(where(b, Region="South")))),
        ("What is the average 30+ DPD % of branches in the North region?",
         lambda: f"{mean([r['30+ DPD %'] for r in where(b, Region='North')]):.2f}"),
        ("What is the total outstanding across all loan products?",
         lambda: total(p, "Outstanding")),
        ("What is the gross NPA % of the personal loan product?",
         lambda: str(where(p, Product="Personal loan")[0]["Gross NPA %"])),
        ("How many branches have a 30+ DPD % above 6?",
         lambda: str(sum(r["30+ DPD %"] > 6 for r in b))),
        ("Who is the credit manager of the Kochi branch?",
         lambda: str(where(b, Branch="Kochi")[0]["Credit Manager"])),
        ("Which branch has the lowest total exposure?",
         lambda: str(min(b, key=lambda r: r["Total"])["Branch"])),
        ("What is the total sanctioned amount of the top 20 exposures rated MR-4?",
         lambda: total(where(top, Rating="MR-4"), "Sanctioned")),
        # Written after the prompt and checks were settled, and not used to change them.
        ("What is the combined personal loan exposure of the East region branches?",
         lambda: total(where(b, Region="East"), "Personal loan")),
        ("Which product has the lowest net NPA %?",
         lambda: str(min(p, key=lambda r: r["Net NPA %"])["Product"])),
        ("How many of the top 20 exposures have a DPD above 0?",
         lambda: str(sum(r["DPD"] > 0 for r in top))),
        ("What is the total exposure of the Surat branch?",
         lambda: str(where(b, Branch="Surat")[0]["Total"])),
        ("What is the average LTV % of the SME owner exposures in the top 20?",
         lambda: f"{mean([r['LTV %'] for r in top if r['Borrower segment'] == 'SME owner']):.2f}"),
    ]  # fmt: skip


def _has(text: str, expected: str) -> bool:
    """The figure in a result cell, not inside a longer number or in the filter line."""
    cells = [c.strip() for c in re.findall(r"\|([^|\n]+)", text)]
    if re.fullmatch(r"[\d.]+", expected):
        digits = len(expected.partition(".")[2])
        numbers = [float(c) for c in cells if re.fullmatch(r"-?[\d.]+", c)]
        return any(round(n, digits) == float(expected) for n in numbers)
    return expected in cells


def test_ac_tsq_09_register_questions_with_the_local_model() -> None:
    settings = load_settings()
    if settings.llm_provider != "local":
        pytest.skip("runs on the local provider")

    async def go() -> list[tuple[str, str, bool, str]]:
        llm = OllamaLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))
        async with world() as w:
            try:
                parser = DoclingParser()
                for name in FILES:
                    parsed = await parser.parse((DOCS / name).read_bytes(), name)
                    ap = w.put(doc=uuid.uuid4(), parsed=parsed, title=Path(name).stem)
                    assert await w.index(ap.document_id) == "indexed"
                svc = TableQueryService(w.sessions, w.reader, llm, 5, 50, 3000)
                out = []
                for question, expected in _questions():
                    hits = await svc.answer(T, question, scope(LOANS))
                    text = hits[0].text if hits else "(no evidence)"
                    out.append((question, expected(), _has(text, expected()), text))
                return out
            finally:
                await llm.aclose()

    results = asyncio.run(go())
    for question, want, ok, text in results:
        print(f"{'PASS' if ok else 'FAIL'} {question} want={want}\n{text}\n")  # noqa: T201
    good = [ok for *_, ok, _ in results]
    assert (sum(good[:10]) >= 8, sum(good[10:]) >= 4) == (True, True), good
