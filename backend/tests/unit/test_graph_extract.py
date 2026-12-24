"""Spec 019: what the LLM returns is checked against the text; codes need no LLM."""

import uuid

import pytest

from app.modules.graphrag.extract import (
    DocumentName,
    RawExtraction,
    chunk_edges,
    clean_extraction,
    document_codes,
    document_name,
    key,
    title_edge,
)
from app.modules.graphrag.query import pick_seeds, question_words, rank_passages
from app.modules.graphrag.schemas import EntityType, RelationType
from app.modules.graphrag.store import FoundRelation

TEXT = (
    "The Credit Committee approves loans above INR 2 crore under LC-POL-009. "
    "<PERSON> of the Risk Team maintains the Rate Card."
)


def raw(**data: object) -> RawExtraction:
    return RawExtraction.model_validate(data)


def test_fr_grf_04_names_must_stand_in_the_text_and_types_are_mapped() -> None:
    out = clean_extraction(
        raw(
            entities=[
                {"name": "Credit  Committee", "type": "ROLE"},
                {"name": "Rate Card", "type": "spreadsheet"},
                {"name": "Audit Board", "type": "role"},  # invented
                {"name": "ate Card", "type": "role"},  # part of a word
                {"name": "<PERSON>", "type": "role"},
                {"name": "Person", "type": "role"},  # placeholder without its brackets
                {"name": "2"},
            ],
            relations=[
                {"source": "credit committee", "type": "Responsible for", "target": "Rate Card"},
                {"source": "Credit Committee", "type": "invented", "target": "Rate Card"},
                {"source": "Credit Committee", "type": "mentions", "target": "Rate Card"},
                {"source": "Credit Committee", "type": "approves", "target": "Audit Board"},
                {"source": "Rate Card", "type": "requires", "target": "rate card"},
            ],
        ),
        TEXT,
    )
    assert [(e.name, e.type) for e in out.entities] == [
        ("Credit Committee", EntityType.ROLE),
        ("Rate Card", EntityType.CONCEPT),
    ]
    assert [(r.source, r.type.value, r.target) for r in out.relations] == [
        ("Credit Committee", "responsible_for", "Rate Card"),
        ("Credit Committee", "related_to", "Rate Card"),
    ]


@pytest.mark.parametrize(
    ("text", "codes"),
    [
        ("see LC-POL-001, LC-MEM-2026-22 and (LC-BRD-2026-Q3).", 3),
        ("LC-POL-001_Retail_Policy", 1),
        ("form RC-F-014", 1),
        ("branch BR-101, rule TM-014, MR-3, COVID-19, ABC-LC-POL", 0),
        ("LC-POL-001 and LC-POL-001", 1),
    ],
)
def test_fr_grf_05_document_codes(text: str, codes: int) -> None:
    assert len(document_codes(text)) == codes


@pytest.mark.parametrize(
    ("title", "filename", "name", "label"),
    [
        ("LC-POL-001_Retail_Credit_Policy_v4.1.docx", "LC-POL-001_Retail_Credit_Policy_v4.1.docx",
         "LC-POL-001", "Retail Credit Policy"),
        ("Collateral Valuation Policy", "LC-POL-009_x.pdf", "LC-POL-009",
         "Collateral Valuation Policy"),
        ("Staff handbook", "handbook.pdf", "Staff handbook", None),
        ("LC-POL-009.pdf", "LC-POL-009.pdf", "LC-POL-009", None),
    ],
)  # fmt: skip
def test_a_document_is_known_by_its_code(
    title: str, filename: str, name: str, label: str | None
) -> None:
    got = document_name(title, filename)
    assert got.name == name
    assert label is None or got.title == label


def test_ac_grf_04_a_code_links_documents_without_the_llm() -> None:
    doc = DocumentName("LC-POL-001", "Retail Credit Policy")
    edges = chunk_edges(doc, 3, "LC-POL-001 follows LC-POL-009.", "h", clean_extraction(raw(), ""))
    assert [(e.source, e.type.value, e.target, e.chunk_index) for e in edges] == [
        ("LC-POL-001", "references", "LC-POL-009", 3)
    ]
    title = title_edge(doc)
    assert title is not None and title.type == RelationType.TITLED
    assert title_edge(DocumentName("Handbook", None)) is None


def test_fr_grf_07_same_name_same_key() -> None:
    assert key("The Credit-Committee") == key("credit committee")
    assert key("The") == "the"


def test_fr_grf_10_question_words_are_plain_tokens() -> None:
    words = question_words('Which documents refer to "Rate Card" OR name:* ~2 \\ LC-POL-009?')
    assert {"rate", "card", "lc", "pol", "009"} <= set(words)
    assert all(w.isalnum() for w in words) and not {"which", "or", "to"} & set(words)


def test_fr_grf_10_seeds_are_named_in_the_question() -> None:
    names = ["Collateral Valuation Policy", "policy", "Leave Policy", "Policies", "Audit"]
    question = "Which documents refer to the Collateral Valuation Policy?"
    assert pick_seeds(question, [(n, n) for n in names]) == ["Collateral Valuation Policy"]
    assert pick_seeds("Who are the credit managers?", [("m", "Credit Manager")]) == ["m"]
    codes = [("1", "LC-POL-001"), ("9", "LC-POL-009")]
    assert pick_seeds("What refers to LC-POL-009?", codes) == ["9"]
    assert pick_seeds("What about it?", [("p", "Policy")]) == []


def rel(doc: uuid.UUID, text: str, kind: str, target: str = "b") -> FoundRelation:
    return FoundRelation("a", kind, target, "a", target, doc, doc, doc, 0, text)


def test_fr_grf_10_every_document_shows_its_best_passage_first() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    first = [rel(a, "a1", "requires"), rel(a, "a1", "approves"), rel(a, "a2", "requires")]
    first += [rel(b, "b1", "mentions"), rel(b, "b1", "mentions")]
    ranked = rank_passages([first, [rel(b, "b2", "requires", "c")]])
    assert [p.text_hash for p in ranked] == ["a1", "b2", "a2", "b1"]
    assert len(ranked[3].relations) == 1  # the same relation twice counts once


def test_fr_grf_04_control_characters_are_removed_from_names() -> None:
    raw = RawExtraction.model_validate(
        {"entities": [{"name": "Credit\x00Committee", "type": "role"}], "relations": []}
    )
    (entity,) = clean_extraction(raw, "The Credit Committee meets.").entities
    assert entity.name == "Credit Committee"
