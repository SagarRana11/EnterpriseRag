"""FR-CHK-03 / FR-CHK-04: structure-aware recursive chunking with cl100k_base."""

import pytest
import tiktoken

from app.modules.chunking.chunker import Chunk, _cells, chunk_document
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
        ("table", "Table under: T\nBefore.\n\n" + table),
        ("text", "After."),
    ]


def test_d_0138_table_context_has_section_path_and_skips_long_lead_in() -> None:
    table = "| a | b |\n|---|---|\n| 1 | 2 |"
    long_text = _sentences(10)
    doc = _doc(
        _el(long_text, ["Sheet: Risks", "Open"]), _el(table, ["Sheet: Risks", "Open"], kind="table")
    )
    tables = [c for c in _chunks(doc) if c.kind == "table"]
    assert [c.text for c in tables] == ["Table under: Sheet: Risks > Open\n\n" + table]
    [bare] = _chunks(_doc(_el(table, [], kind="table")))
    assert bare.text == table


def test_fr_chk_03_large_table_split_by_rows_with_header() -> None:
    header = "| name | value |\n|---|---|"
    rows = [f"| row{i} | value number {i} |" for i in range(200)]
    table = header + "\n" + "\n".join(rows)
    chunks = _chunks(_doc(_el(table, ["T"], page=2, kind="table")), max_tokens=120, overlap=20)
    assert len(chunks) > 1
    assert all(c.kind == "table" and c.page_start == 2 for c in chunks)
    head = "Table under: T\n\n" + header + "\n"
    assert all(c.text.startswith(head) and _n(c.text) <= 120 for c in chunks)
    body = [line for c in chunks for line in c.text.split("\n")[4:]]
    assert body == rows  # no row lost, duplicated or reordered


def test_fr_chk_03_table_without_rule_uses_first_line_as_header() -> None:
    table = "h1, h2\n" + "\n".join(f"v{i}, w{i} and some longer content" for i in range(100))
    chunks = _chunks(_doc(_el(table, ["T"], kind="table")), max_tokens=60, overlap=10)
    assert len(chunks) > 1
    assert all(c.text.startswith("Table under: T\n\nh1, h2\n") for c in chunks)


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
        assert tables and all("| k | v |\n|---|---|" in c.text for c in tables)


def test_fr_fig_08_figure_indexed_as_text() -> None:
    doc = _doc(
        _el("Steps 1 to 3 happen in Epic.", ["How it works"]),
        _el("Epic Bridges forwards the order message.", ["How it works"], page=1, kind="figure"),
    )
    chunks = _chunks(doc)
    assert len(chunks) == 1 and chunks[0].kind == "text"
    assert "Epic Bridges" in chunks[0].text and chunks[0].section == ("How it works",)


def test_ac_chk_09_short_section_merges_into_next_of_same_parent() -> None:
    doc = _doc(
        _el("A", ["A"], kind="heading"),
        _el("Short intro.", ["A"]),
        _el("A1", ["A", "A1"], kind="heading"),
        _el("Child body. " + _sentences(12), ["A", "A1"]),
        _el("B", ["B"], kind="heading"),
        _el("Stops: A plus A1 is over the floor.", ["B"]),
    )
    chunks = chunk_document(doc, ENC, 512, 64, min_section_tokens=100)
    assert [c.section for c in chunks] == [("A",), ("B",)]
    assert chunks[0].text.startswith("A\n\nShort intro.") and "A1\n\nChild body." in chunks[0].text


def test_ac_chk_09_no_merge_across_parents_or_when_off() -> None:
    doc = _doc(
        _el("Short.", ["A", "A1"]),
        _el("Other.", ["B", "B1"]),
    )
    assert len(chunk_document(doc, ENC, 512, 64, min_section_tokens=100)) == 2
    sib = _doc(_el("Short.", ["A"]), _el("Next.", ["B"]))
    assert len(chunk_document(sib, ENC, 512, 64, min_section_tokens=0)) == 2
    assert len(chunk_document(sib, ENC, 512, 64, min_section_tokens=100)) == 1


def test_ac_chk_10_small_sibling_run_is_one_chunk_under_parent() -> None:
    doc = _doc(
        _el("Parts", ["Bike", "Parts"], kind="heading"),
        _el("| a | b |\n|---|---|\n" + "| x | y |\n" * 60, ["Bike", "Parts"], kind="table"),
        _el("Systems", ["Bike", "Systems"], kind="heading"),
        *[
            e
            for name in ("Chassis", "Engine", "Drivetrain", "Suspension", "Controls")
            for e in (
                _el(name, ["Bike", "Systems", name], kind="heading"),
                _el(f"{name} does one job well.", ["Bike", "Systems", name]),
            )
        ],
    )
    chunks = chunk_document(doc, ENC, 512, 64, min_section_tokens=100)
    systems = [c for c in chunks if "Chassis" in c.text]
    assert len(systems) == 1 and systems[0].section == ("Bike", "Systems")
    assert "Controls does one job well." in systems[0].text
    assert "Systems" not in chunks[0].text  # the big table group does not absorb it


def test_ac_chk_11_long_figure_description_is_its_own_chunk() -> None:
    # Half of max_tokens (256) or more stands alone.
    long_fig = "Flow: " + _sentences(30)
    doc = _doc(
        _el("Intro text.", ["Flows"]),
        _el(long_fig, ["Flows"], kind="figure"),
        _el("Small icon.", ["Flows"], kind="figure"),
        _el("Outro text.", ["Flows"]),
    )
    chunks = chunk_document(doc, ENC, 512, 64, min_section_tokens=100)
    assert [c.text.strip()[:6] for c in chunks] == ["Intro ", "Flow: ", "Small "]
    assert "Outro text." in chunks[2].text
    assert len(chunk_document(doc, ENC, 512, 64)) == 1  # off when min_section_tokens is 0


def test_d_0138_heading_alone_before_table_is_not_its_own_chunk() -> None:
    table = "| a | b |\n|---|---|\n| 1 | 2 |"
    doc = _doc(
        _el("Sheet: Risks", ["Sheet: Risks"], kind="heading"),
        _el(table, ["Sheet: Risks"], kind="table"),
    )
    assert [c.text for c in _chunks(doc)] == ["Table under: Sheet: Risks\n\n" + table]


def test_ac_chk_16_long_top_level_section_keeps_its_own_title() -> None:
    doc = _doc(
        _el("Lakshmi N.", ["Lakshmi N."], page=4, kind="heading"),
        _el("Signature of the employee", ["Lakshmi N."], page=4),
        _el("Minutes", ["Minutes"], page=5, kind="heading"),
        _el(_sentences(30), ["Minutes"], page=5),
        _el("| Action | Due |\n|---|---|\n| Cars | Noon |", ["Minutes"], page=5, kind="table"),
    )
    chunks = chunk_document(doc, ENC, 512, 64, min_section_tokens=100)
    assert [(c.section, c.page_start) for c in chunks] == [
        (("Lakshmi N.",), 4),
        (("Minutes",), 5),
        (("Minutes",), 5),
    ]
    assert chunks[2].text.startswith("Table under: Minutes")


def test_ac_chk_16_long_section_still_merges_under_a_shared_heading() -> None:
    doc = _doc(_el("Short.", ["A", "A1"]), _el(_sentences(30), ["A", "A2"]))
    chunks = chunk_document(doc, ENC, 512, 64, min_section_tokens=100)
    assert [c.section for c in chunks] == [("A",)]


def _md(*rows: list[str]) -> str:
    lines = ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join([lines[0], "|" + "---|" * len(rows[0]), *lines[1:]])


def _table_lines(chunk: Chunk) -> list[str]:
    return [line for line in chunk.text.split("\n") if line.startswith("|")]


STAFF = [[f"E{i}", f"Person {i}", f"{i}.5", str(i % 5)] for i in range(80)]


def test_ac_chk_17_column_padding_is_removed_and_text_kept() -> None:
    padded = (
        "| Name        | Amount   |\n|-------------|----------|\n"
        "| a \\| b      | 12       |\n|             | 13       |"
    )
    [c] = _chunks(_doc(_el(padded, [], kind="table")))
    assert c.text == "| Name | Amount |\n|---|---|\n| a \\| b | 12 |\n| | 13 |"


def test_ac_chk_18_every_part_names_group_and_column() -> None:
    table = _md(["Person", "Person", "Pay", "Pay"], ["ID", "Name", "CTC", "Rating"], *STAFF)
    chunks = _chunks(_doc(_el(table, ["Staff"], kind="table")), max_tokens=150, overlap=0)
    assert len(chunks) > 2
    head = "| Person / ID | Person / Name | Pay / CTC | Pay / Rating |"
    assert all(_table_lines(c)[0] == head and _n(c.text) <= 150 for c in chunks)
    body = [line for c in chunks for line in _table_lines(c)[2:]]
    assert body == ["| " + " | ".join(r) + " |" for r in STAFF]


def test_ac_chk_18_same_name_in_both_rows_is_written_once() -> None:
    table = _md(["ID", "Name", "Pay", "Pay"], ["ID", "Name", "CTC", "Rating"], *STAFF)
    chunks = _chunks(_doc(_el(table, [], kind="table")), max_tokens=120, overlap=0)
    assert {_table_lines(c)[0] for c in chunks} == {"| ID | Name | Pay / CTC | Pay / Rating |"}


def test_ac_chk_18_title_rows_go_above_the_table() -> None:
    names = ["ID", "Name", "CTC", "Rating"]
    table = _md(["Staff list 2026", "", "", ""], ["In lakh"] * 4, names, *STAFF)
    chunks = _chunks(_doc(_el(table, [], kind="table")), max_tokens=120, overlap=0)
    head = "Staff list 2026\nIn lakh\n\n| ID | Name | CTC | Rating |\n"
    assert len(chunks) > 2 and all(c.text.startswith(head) for c in chunks)


@pytest.mark.parametrize(
    "rows",
    [
        # The second row holds values.
        [["Item", "Fee", "Fee"], ["Card", "100", "200"], *[["Loan", "10", "20"]] * 60],
        [["Item", "Fee", "Fee"], ["Card", "INR 5", "Free"], *[["Loan", "10", "20"]] * 60],
        # Words only: nothing shows that the second row is a header.
        [["Item", "Who", "Who"], ["Card", "Asha", "Ravi"], *[["Loan", "Mina", "Omar"]] * 60],
        # A blank name: a section row, not column names.
        [["Doc", "Doc", "Code"], ["A", "For firms", ""], *[["1", "PAN", "10"]] * 60],
        # A table of contents.
        [["Intro ........ 1", ""], ["Rules", "Page"], *[["Part", "10"]] * 60],
    ],
)
def test_ac_chk_18_doubtful_header_is_left_as_it_is(rows: list[list[str]]) -> None:
    chunks = _chunks(_doc(_el(_md(*rows), [], kind="table")), max_tokens=60, overlap=0)
    assert [_cells(_table_lines(c)[0]) for c in chunks] == [rows[0]] * len(chunks)
    body = [_cells(line) for c in chunks for line in _table_lines(c)[2:]]
    assert body == rows[1:]


def test_ac_chk_18_title_too_long_to_repeat_is_not_lost() -> None:
    names = ["ID", "Name", "CTC", "Rating"]
    table = _md([_sentences(6), "", "", ""], names, *STAFF)
    chunks = _chunks(_doc(_el(table, [], kind="table")), max_tokens=120, overlap=0)
    text = " ".join(c.text for c in chunks)
    assert "S0 is a sentence" in text and "S5 is a sentence" in text


def test_ac_chk_19_wide_table_is_divided_by_columns() -> None:
    names = ["Grade", *[f"City number {i} / Mid" for i in range(40)]]
    rows = [[f"G{g}", *[f"{g}.{i}" for i in range(40)]] for g in range(10)]
    chunks = _chunks(_doc(_el(_md(names, *rows), ["Bands"], kind="table")), 200, 0)
    assert all(_n(c.text) <= 200 for c in chunks)
    seen: dict[tuple[str, str], str] = {}
    for c in chunks:
        head, _, *body = [_cells(line) for line in _table_lines(c)]
        assert head[0] == "Grade"
        for row in body:
            assert len(row) == len(head)  # no row is cut
            seen |= {(row[0], name): value for name, value in zip(head[1:], row[1:], strict=True)}
    assert seen == {(r[0], n): v for r in rows for n, v in zip(names[1:], r[1:], strict=True)}
