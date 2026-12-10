"""FR-CHK-03 / FR-CHK-04: structure-aware recursive chunking with cl100k_base."""

import pytest
import tiktoken

from app.modules.chunking.chunker import Chunk, chunk_document
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement

ENC = tiktoken.get_encoding("cl100k_base")


def _n(text: str) -> int:
    return len(ENC.encode(text))


def _doc(*elements: ParsedElement) -> ParsedDocument:
    return ParsedDocument(page_count=3, elements=list(elements))


def _el(text: str, section: list[str], page: int | None = 1, kind: str = "text") -> ParsedElement:
    return ParsedElement(kind=kind, text=text, page=page, section=section)  # type: ignore[arg-type]


def _chunks(doc: ParsedDocument, max_tokens: int = 512, overlap: int = 64) -> list[Chunk]:
    return chunk_document(doc, ENC, max_tokens, overlap)


def _sentences(n: int, prefix: str = "S") -> str:
    return " ".join(f"{prefix}{i} is a sentence about indexing documents well." for i in range(n))


def test_fr_chk_03_small_section_is_one_chunk_with_heading() -> None:
    doc = _doc(
        _el("Intro", ["Intro"], kind="heading"),
        _el("Hello world.", ["Intro"]),
    )
    [c] = _chunks(doc)
    assert c.text == "Intro\n\nHello world."
    assert (c.section, c.page_start, c.page_end, c.kind) == (("Intro",), 1, 1, "text")


def test_fr_chk_03_chunks_never_cross_sections() -> None:
    doc = _doc(_el("Alpha text.", ["A"]), _el("Beta text.", ["B"]), _el("More alpha.", ["A"]))
    chunks = _chunks(doc)
    assert [c.section for c in chunks] == [("A",), ("B",), ("A",)]
    assert [c.text for c in chunks] == ["Alpha text.", "Beta text.", "More alpha."]


def test_fr_chk_03_long_text_respects_limit_and_overlaps() -> None:
    text = _sentences(200)
    chunks = _chunks(_doc(_el(text, ["Body"])), max_tokens=100, overlap=20)
    assert len(chunks) > 5
    assert all(_n(c.text) <= 100 for c in chunks)
    for a, b in zip(chunks, chunks[1:], strict=False):
        # A trailing run of a's sentences starts b, within the overlap budget.
        shared = next(
            a.text[i:]
            for i in range(len(a.text))
            if a.text[i - 1 : i] in ("", " ") and b.text.startswith(a.text[i:])
        )
        assert shared and _n(shared) <= 20
    # Every sentence survives.
    joined = " ".join(c.text for c in chunks)
    for i in (0, 57, 199):
        assert f"S{i} is a sentence" in joined


def test_fr_chk_03_zero_overlap_partitions_text() -> None:
    text = _sentences(60)
    chunks = _chunks(_doc(_el(text, ["X"])), max_tokens=80, overlap=0)
    assert " ".join(c.text for c in chunks) == text


def test_fr_chk_03_paragraphs_split_before_sentences() -> None:
    p1, p2 = _sentences(5, "A"), _sentences(5, "B")
    chunks = _chunks(_doc(_el(p1 + "\n\n" + p2, ["X"])), max_tokens=_n(p1) + 5, overlap=0)
    assert [c.text for c in chunks] == [p1, p2]


def test_fr_chk_03_word_longer_than_limit_is_hard_split() -> None:
    word = "x" * 5000
    chunks = _chunks(_doc(_el(word, ["X"])), max_tokens=50, overlap=10)
    assert len(chunks) > 1
    assert all(_n(c.text) <= 50 for c in chunks)
    assert "".join(c.text for c in chunks).count("x") >= 5000


def test_fr_chk_03_small_table_is_one_chunk() -> None:
    table = "| a | b |\n|---|---|\n| 1 | 2 |"
    doc = _doc(_el("Before.", ["T"]), _el(table, ["T"], kind="table"), _el("After.", ["T"]))
    chunks = _chunks(doc)
    assert [(c.kind, c.text) for c in chunks] == [
        ("text", "Before."),
        ("table", table),
        ("text", "After."),
    ]


def test_fr_chk_03_large_table_split_by_rows_with_header() -> None:
    header = "| name | value |\n|---|---|"
    rows = [f"| row{i} | value number {i} |" for i in range(200)]
    table = header + "\n" + "\n".join(rows)
    chunks = _chunks(_doc(_el(table, ["T"], page=2, kind="table")), max_tokens=120, overlap=20)
    assert len(chunks) > 1
    assert all(c.kind == "table" and c.page_start == 2 for c in chunks)
    assert all(c.text.startswith(header + "\n") and _n(c.text) <= 120 for c in chunks)
    body = [line for c in chunks for line in c.text.split("\n")[2:]]
    assert body == rows  # no row lost, duplicated or reordered


def test_fr_chk_03_table_without_rule_uses_first_line_as_header() -> None:
    table = "h1, h2\n" + "\n".join(f"v{i}, w{i} and some longer content" for i in range(100))
    chunks = _chunks(_doc(_el(table, ["T"], kind="table")), max_tokens=60, overlap=10)
    assert len(chunks) > 1
    assert all(c.text.startswith("h1, h2\n") for c in chunks)


def test_fr_chk_04_page_range_spans_elements() -> None:
    doc = _doc(_el("Page one.", ["S"], page=1), _el("Page three.", ["S"], page=3))
    [c] = _chunks(doc)
    assert (c.page_start, c.page_end) == (1, 3)


def test_fr_chk_04_no_pages_gives_none() -> None:
    [c] = _chunks(_doc(_el("Markdown text.", [], page=None)))
    assert (c.section, c.page_start, c.page_end) == ((), None, None)


def test_fr_chk_03_empty_document_gives_no_chunks() -> None:
    assert _chunks(_doc()) == []
    assert _chunks(_doc(_el("   \n", ["X"]))) == []


def test_fr_chk_03_overlap_must_be_below_limit() -> None:
    with pytest.raises(ValueError, match="overlap"):
        _chunks(_doc(_el("x", [])), max_tokens=10, overlap=10)


def test_fr_chk_03_hard_split_keeps_multibyte_characters() -> None:
    text = "数据索引测试😀" * 300
    chunks = _chunks(_doc(_el(text, ["X"])), max_tokens=7, overlap=0)
    assert all("�" not in c.text and _n(c.text) <= 7 for c in chunks)
    assert "".join(c.text for c in chunks) == text


_MIXED = [
    "Plain English sentences about retrieval. " * 40,
    "数据索引测试😀。" * 80,
    "y" * 3000,
    "Line one\nLine two\n\nNew paragraph! Another? Yes. " * 30,
]
_TABLE = "| k | v |\n|---|---|\n" + "\n".join(
    f"| 键{i} | 😀 value {i} {'z' * 40} |" for i in range(60)
)


@pytest.mark.parametrize(("max_tokens", "overlap"), [(8, 0), (20, 5), (64, 16), (512, 64)])
def test_fr_chk_03_invariants_on_mixed_input(max_tokens: int, overlap: int) -> None:
    elements = [_el(t, [f"S{i % 3}"], page=i + 1) for i, t in enumerate(_MIXED)] + [
        _el(_TABLE, ["S1"], page=9, kind="table")
    ]
    chunks = _chunks(_doc(*elements), max_tokens=max_tokens, overlap=overlap)
    assert chunks
    for c in chunks:
        assert _n(c.text) <= max_tokens
        assert "�" not in c.text
    sections = {tuple(e.section) for e in elements}
    assert {c.section for c in chunks} <= sections
    tables = [c for c in chunks if c.kind == "table"]
    if max_tokens >= 20:
        assert tables and all(c.text.startswith("| k | v |\n|---|---|") for c in tables)
