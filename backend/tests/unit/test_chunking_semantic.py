"""FR-CK2-09: semantic boundaries inside a section from neighbouring element embeddings."""

import tiktoken

from app.modules.chunking.chunker import chunk_document
from app.modules.chunking.semantic import semantic_breaks
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement

ENC = tiktoken.get_encoding("cl100k_base")


def _el(text: str, kind: str = "text", section: tuple[str, ...] = ("S",)) -> ParsedElement:
    return ParsedElement(kind=kind, text=text, page=1, section=list(section))  # type: ignore[arg-type]


def test_fr_ck2_09_break_where_similarity_drops() -> None:
    els = [_el("a"), _el("b"), _el("c")]
    vecs = [[1.0, 0.0], [0.9, 0.1], [0.0, 1.0]]
    assert semantic_breaks(els, vecs, threshold=0.5) == frozenset({2})


def test_fr_ck2_09_no_break_across_sections_or_non_text() -> None:
    els = [_el("a"), _el("t", kind="table"), _el("b"), _el("c", section=("T",))]
    vecs = [[1.0, 0.0], [0.0, 1.0], [0.0, 1.0], [1.0, 0.0]]
    assert semantic_breaks(els, vecs, threshold=0.5) == frozenset()


def test_fr_ck2_09_zero_vector_is_not_a_break() -> None:
    assert semantic_breaks([_el("a"), _el("b")], [[0.0, 0.0], [1.0, 0.0]], 0.5) == frozenset()


def test_fr_ck2_09_chunker_does_not_pack_across_break() -> None:
    doc = ParsedDocument(
        page_count=1, elements=[_el("Invoices are due in 30 days."), _el("Parking is free.")]
    )
    assert len(chunk_document(doc, ENC, 512, 64)) == 1
    split = chunk_document(doc, ENC, 512, 64, breaks=frozenset({1}))
    assert [c.text.strip() for c in split] == ["Invoices are due in 30 days.", "Parking is free."]
