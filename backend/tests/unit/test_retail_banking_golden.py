"""The retail banking evaluation set stays importable and tied to the saved documents."""

from pathlib import Path

import pytest

from app.modules.evaluation import service

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "docs/evaluation/retail-banking/retail-banking-golden.jsonl"
DOCS = ROOT / "docs/retail-banking-real"


def test_every_question_type_is_covered() -> None:
    items = service.parse_golden_jsonl(GOLDEN.read_text())
    assert len(items) == 48
    assert {str(i.type) for i in items} >= {
        "fact",
        "table",
        "paraphrase",
        "confusable",
        "ocr",
        "multi_hop",
        "exact_id",
        "unanswerable",
    }


@pytest.mark.skipif(
    not any(DOCS.glob("*.pdf")), reason="real bank documents are not in this checkout"
)
def test_every_evidence_names_exactly_one_saved_document() -> None:
    names = [p.name for p in DOCS.iterdir()]
    for item in service.parse_golden_jsonl(GOLDEN.read_text()):
        for ev in item.evidence:
            assert sum(n.startswith(ev.doc) for n in names) == 1, (item.id, ev.doc)
