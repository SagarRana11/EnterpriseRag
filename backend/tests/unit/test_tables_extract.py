"""Spec 018: typed tables from parsed output, and values for unsaved XLSX formulas."""

import io
import time
from datetime import date, timedelta

import pytest
from openpyxl import Workbook, load_workbook  # type: ignore[import-untyped]
from openpyxl.worksheet.formula import ArrayFormula  # type: ignore[import-untyped]

from app.modules.ingestion.formulas import fill_formulas
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.tables.extract import extract_tables, parse_date, parse_number
from app.modules.tables.schemas import ColumnType


def md(*rows: list[str]) -> str:
    lines = ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join([lines[0], "|" + "---|" * len(rows[0]), *lines[1:]])


def doc(*elements: tuple[str, str]) -> ParsedDocument:
    return ParsedDocument(
        page_count=1,
        elements=[ParsedElement(kind=k, text=t, page=1, section=["S"]) for k, t in elements],  # type: ignore[arg-type]
    )


BRANCHES = md(["Branch", "Region", "Home loan"], ["A", "West", "1.5"], ["B", "South", "2"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9842.5", (9842.5, "")),
        ("INR 25,000", (25000, "INR")),
        ("₹1,50,000", (150000, "INR")),
        ("Rs. 40", (40, "INR")),
        ("45%", (45, "%")),
        ("(1,200.50)", (-1200.5, "")),
        ("-3", (-3, "")),
        ("65 (salaried)", None),
        ("1,2", None),
        ("99,95", None),  # a decimal comma
        ("1,50,00,000", (15000000, "")),
        ("BR-101", None),
        ("30 days", None),
    ],
)
def test_fr_tsq_04_parse_number(text: str, expected: tuple[float, str] | None) -> None:
    assert parse_number(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-11-01", "2026-11-01"),
        ("2026-11-01 00:00:00", "2026-11-01"),
        ("30 Sep 2026", "2026-09-30"),
        ("03/04/2026", None),  # day and month could be swapped
        ("Jun 2027", None),
    ],
)
def test_fr_tsq_04_parse_date(text: str, expected: str | None) -> None:
    assert parse_date(text) == expected


def test_ac_tsq_01_types_caption_and_values() -> None:
    title = md(["Portfolio, INR crore"])
    (t,) = extract_tables(doc(("table", title), ("table", BRANCHES)), 100).tables
    assert t.caption == "Portfolio, INR crore"
    assert [(c.name, c.type) for c in t.columns] == [
        ("Branch", ColumnType.TEXT),
        ("Region", ColumnType.TEXT),
        ("Home loan", ColumnType.NUMBER),
    ]
    assert t.rows == [["A", "West", 1.5], ["B", "South", 2]]
    assert t.columns[1].samples == ["West", "South"]


def test_fr_tsq_02_title_rows_inside_the_table_become_the_caption() -> None:
    merged = md(["Rates 2026", "Rates 2026"], ["Product", "Rate"], ["X", "1%"], ["Y", "2%"])
    (t,) = extract_tables(doc(("table", merged)), 100).tables
    assert t.caption == "Rates 2026"
    assert t.columns[1].unit == "%"


@pytest.mark.parametrize(
    "bad",
    [
        md(["A", ""], ["1", "2"], ["3", "4"]),  # column without a name
        md(["A", "A"], ["1", "2"], ["3", "4"]),  # name used twice
        md(["A", "B"], ["1", "2"]),  # one row
        "| A | B |\n|---|---|\n| 1 | 2 |\n| 3 |",  # ragged
    ],
)
def test_fr_tsq_02_unclean_tables_stay_chunk_only(bad: str) -> None:
    out = extract_tables(doc(("table", bad)), 100)
    assert (out.tables, out.skipped) == ([], 1)


def test_fr_tsq_02_a_table_above_the_row_cap_is_not_stored_in_part() -> None:
    out = extract_tables(doc(("table", BRANCHES)), 1)
    assert (out.tables, out.skipped) == ([], 1)


def test_fr_tsq_04_one_bad_cell_or_leading_zeros_keep_the_column_text() -> None:
    t = md(["Id", "Amount", "Gap"], ["001", "5", "1"], ["002", "about 6", "-"])
    (out,) = extract_tables(doc(("table", t)), 100).tables
    assert [c.type for c in out.columns] == [ColumnType.TEXT, ColumnType.TEXT, ColumnType.NUMBER]
    assert out.rows[1][2] is None


def test_fr_tsq_05_total_rows_are_marked() -> None:
    t = md(["Product", "Amount"], ["Home", "5"], ["Car", "6"], ["Grand Total", "11"])
    (out,) = extract_tables(doc(("table", t)), 100).tables
    assert out.totals == [False, False, True]
    assert "Grand Total" not in out.columns[0].samples


@pytest.mark.parametrize("row", [["-", "Total", "11"], ["3", "Sub-total", "11"]])
def test_fr_tsq_05_the_label_need_not_be_in_the_first_column(row: list[str]) -> None:
    t = md(["No", "Product", "Amount"], ["1", "Home", "5"], ["2", "Car", "6"], row)
    (out,) = extract_tables(doc(("table", t)), 100).tables
    assert out.totals == [False, False, True]


def test_fr_tsq_06_a_table_with_its_own_title_is_not_joined() -> None:
    def year(n: str) -> str:
        return md([n, n], ["Branch", "Loans"], ["A", "1"], ["B", "2"])

    out = extract_tables(doc(("table", year("FY2023")), ("table", year("FY2024"))), 100).tables
    assert [(t.caption, len(t.rows)) for t in out] == [("FY2023", 2), ("FY2024", 2)]


def test_fr_tsq_06_a_continuation_without_its_header_is_joined() -> None:
    (t,) = extract_tables(
        doc(("table", BRANCHES), ("table", md(["C", "East", "3"], ["D", "East", "4"]))), 100
    ).tables
    assert [r[0] for r in t.rows] == ["A", "B", "C", "D"]
    # Equal amounts, an empty cell, or no amount: still data rows.
    for first in (["C", "East", "3"], ["C", "", "3"], ["C", "East", "-"]):
        (t,) = extract_tables(doc(("table", BRANCHES), ("table", md(first))), 100).tables
        assert len(t.rows) == 3
    other = md(["Code", "Name", "Limit"], ["x", "y", "3"], ["z", "w", "4"])
    assert extract_tables(doc(("table", BRANCHES), ("table", other)), 100).tables == []
    apart = doc(("table", BRANCHES), ("text", "Limits:"), ("table", other))
    assert len(extract_tables(apart, 100).tables) == 2


def test_fr_tsq_06_year_columns_do_not_join_two_tables() -> None:
    def years(name: str, a: str, b: str) -> str:
        return md([name, a, b], ["x", "1", "2"], ["y", "3", "4"])

    first = ("table", years("Metric", "2023", "2024"))
    out = extract_tables(doc(first, ("table", years("Product", "2023", "2024"))), 9)
    assert [len(t.rows) for t in out.tables] == [2, 2]
    # Other years could be amounts: `Agra | 1950 | 2010`.
    out = extract_tables(doc(first, ("table", years("Product", "2024", "2025"))), 9)
    assert (out.tables, out.skipped) == ([], 1)
    # A year over an amount column, below a header in words: data or a header, nobody can tell.
    out = extract_tables(
        doc(
            ("table", md(["P", "Loans"], ["x", "1"], ["y", "3"])),
            ("table", md(["Q", "2023"], ["z", "5"], ["w", "6"])),
        ),
        9,
    )
    assert (out.tables, out.skipped) == ([], 1)
    opened = md(["P", "Opened"], ["x", "1999"], ["y", "2003"])
    (t,) = extract_tables(doc(("table", opened), ("table", md(["z", "2010"]))), 9).tables
    assert len(t.rows) == 3


def test_fr_tsq_06_a_ragged_continuation_drops_the_whole_table() -> None:
    ragged = "| C | East | 3 |\n| D | East |"
    out = extract_tables(doc(("table", BRANCHES), ("table", ragged)), 100)
    assert (out.tables, out.skipped) == ([], 1)


def test_fr_tsq_04_percent_and_plain_numbers_do_not_mix() -> None:
    t = md(["A", "Rate", "Fee"], ["x", "45%", "INR 5"], ["y", "0.3", "6"])
    (out,) = extract_tables(doc(("table", t)), 100).tables
    assert [c.type for c in out.columns[1:]] == [ColumnType.TEXT, ColumnType.NUMBER]


def test_fr_tsq_06_a_table_cut_by_a_page_break_is_one_table() -> None:
    more = md(["Branch", "Region", "Home loan"], ["C", "East", "3"])
    joined = extract_tables(doc(("table", BRANCHES), ("table", more)), 100).tables
    assert [len(t.rows) for t in joined] == [3]
    apart = extract_tables(doc(("table", BRANCHES), ("text", "x"), ("table", BRANCHES)), 100)
    assert len(apart.tables) == 2


def test_fr_tsq_03_lead_in_text_is_the_caption_and_pipes_survive() -> None:
    t = md(["Rule", "Note"], ["a \\| b", "x &amp; y"], ["c", "d"])
    (out,) = extract_tables(doc(("text", "Limits in INR lakh:"), ("table", t)), 100).tables
    assert out.caption == "Limits in INR lakh:"
    assert out.rows[0] == ["a | b", "x & y"]


def workbook(**cells: object) -> bytes:
    wb = Workbook()
    for ref, value in cells.items():
        wb.active[ref] = value
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_ac_tsq_02_unsaved_range_formulas_get_values() -> None:
    data = workbook(
        A1=284.7, B1=28, C1=86.4, D1="=SUM(A1:C1)", E1="=AVERAGE($A$1:$C$1)", F1="=SUM(D1:D1)",
        G1="=A1*2", H1="=SUM(G1:G1)",
    )  # fmt: skip
    sheet = load_workbook(io.BytesIO(fill_formulas(data)), data_only=True).active
    assert sheet["D1"].value == 399.1
    assert sheet["E1"].value == pytest.approx(133.0333333)
    assert sheet["F1"].value == 399.1  # a total of a total
    # Not a range function, and a sum that depends on it: unknown, so left empty.
    assert (sheet["G1"].value, sheet["H1"].value) == (None, None)


def test_fr_tsq_07_an_input_that_is_not_known_gives_no_value() -> None:
    data = workbook(
        A1=10, A2=ArrayFormula("A2", "=A1*2"), B1="=SUM(A1:A2)",
        C1=5, C2="#REF!", D1="=SUM(C1:C2)",
        E1=date(2026, 1, 1), E2=3, F1="=COUNT(E1:E2)", G1="=SUM(E1:E2)",
        H1="=SUM(A1:C900000)", J1=timedelta(hours=30), K1="=SUM(J1:J2)",
        L1=4, M1="=SUM(L1:L900000)", N1="=SUM(N1:N2)",
    )  # fmt: skip
    sheet = load_workbook(io.BytesIO(fill_formulas(data)), data_only=True).active
    got = {ref: sheet[ref].value for ref in ("B1", "D1", "F1", "G1", "H1", "K1", "M1", "N1")}
    assert got == {
        "B1": None,
        "D1": None,
        "F1": 2,
        "G1": None,
        "H1": None,
        "K1": None,
        "M1": 4,
        "N1": None,
    }


def test_fr_tsq_07_nested_ranges_are_read_once() -> None:
    cells = {f"{c}{r}": f"=SUM(A{r + 1}:L{r + 1})" for r in range(1, 9) for c in "ABCDEFGHIJKL"}
    data = workbook(**cells, **{f"{c}9": 1 for c in "ABCDEFGHIJKL"})
    start = time.perf_counter()
    sheet = load_workbook(io.BytesIO(fill_formulas(data)), data_only=True).active
    assert sheet["A1"].value == 12**8
    assert time.perf_counter() - start < 5  # it would take hours when each level is repeated


def test_fr_tsq_07_a_workbook_without_gaps_is_not_rewritten() -> None:
    data = workbook(A1=1, B1="text")
    assert fill_formulas(data) is data


def test_fr_tsq_06_an_empty_table_after_a_table_is_skipped() -> None:
    out = extract_tables(doc(("table", BRANCHES), ("table", "|  |  |\n|---|---|\n|  |  |")), 100)
    assert [len(t.rows) for t in out.tables] == [2]


@pytest.mark.parametrize(
    ("first", "part", "rows"),
    [
        (["Name", "Dept"], md(["C", "x"], ["D", "y"], ["E", "y"]), None),
        (["Name", "Dept"], md(["C", "x"]), None),
        (["Code", "Region", "Amount"], md(["North zone", "", ""], ["C", "East", "3"]), None),
        (["Code", "Region", "Amount"], md(["C", "East", "3*"], ["D", "East", "4"]), None),
        (["Code", "Region", "Amount"], "| C | East |\n| D | East | 4 |", None),
        (["Code", "Region", "Amount"], "| Code | Region | Amount |\n| D | East |", None),
        (["Code", "P", "Q"], md(["C", "5", "TBD"], ["D", "6", "7"]), 4),
        (["Month", "Count"], md(["3", "3"]), 3),
        (["Name", "Joined"], md(["C", "2026-01-05"]), 3),
        (["Metric", "30", "60"], md(["Product", "90", "120"], ["x", "1", "2"]), None),
        (["Metric", "2023", "2024"], md(["C", "5", "6"]), 3),
    ],
)
def test_fr_tsq_06_a_table_is_whole_or_not_stored(
    first: list[str], part: str, rows: int | None
) -> None:
    values = {"Region": "East", "Dept": "x", "Joined": "2026-01-01"}
    body = [[values.get(c, str(n)) for c in first] for n in (1, 2)]
    if first[0] != "Month":
        body = [[name, *r[1:]] for name, r in zip("AB", body, strict=True)]
    out = extract_tables(doc(("table", md(first, *body)), ("table", part)), 100)
    assert [len(t.rows) for t in out.tables] == ([] if rows is None else [rows])


def test_fr_tsq_06_a_title_and_a_header_start_another_table() -> None:
    other = md(
        ["Loans", "Loans", "Loans"], ["Id", "Kind", "Limit"], ["x", "a", "3"], ["y", "b", "4"]
    )
    out = extract_tables(doc(("table", BRANCHES), ("table", other)), 100).tables
    assert [(t.caption, len(t.rows)) for t in out] == [("", 2), ("Loans", 2)]


@pytest.mark.parametrize(
    "rows",
    [
        [["Pune", "West", "500"], ["Delhi", "North", "700"], ["Goa", "West", "300"]],
        [["Sanctioned limit", "500"], ["Outstanding", "300"], ["Overdue", "20"]],
        [["A", "2026-01-01"], ["B", "2026-01-02"], ["C", "2026-01-03"]],
        [["Opened", "1999"], ["Closed", "2003"], ["Merged", "2010"]],
        [["Ann", "TBD"], ["Bob", "200"], ["Cy", "300"]],
    ],
)
def test_fr_tsq_02_a_first_row_of_values_is_no_header(rows: list[list[str]]) -> None:
    out = extract_tables(doc(("table", md(*rows))), 100)
    assert (out.tables, out.skipped) == ([], 1)


CITIES = md(["City", "Region", "Amount"], ["Pune", "West", "500"], ["Goa", "West", "300"])
EMPTY = "|  |  |  |\n|---|---|---|\n|  |  |  |"
MORE = md(["Agra", "North", "100"], ["Kochi", "South", "200"], ["Surat", "West", "50"])


@pytest.mark.parametrize(
    "rest",
    [
        [md(["West", "", ""]), MORE],  # a group row that became its own table
        [EMPTY, MORE],
        [EMPTY, md(["West", "", ""]), MORE],
        [md(["Agra", "100"], ["Kochi", "200"], ["X", "5"])],  # a lost column
        # A word over numbers: a header, or a row whose amount is not known yet.
        [md(["Agra", "North", "Pending"], ["Surat", "West", "400"], ["Kochi", "South", "5"])],
        [md(["Agra", "North", "300 approx"], ["Surat", "West", "400"])],
        [
            md(["West", "", ""]),
            md(["Agra", "North", "TBD"], ["Surat", "West", "4"], ["K", "S", "5"]),
        ],
        [md(["Agra", "Pending"], ["Kochi", "200"], ["X", "5"])],
        [md(["North zone", "", ""], ["Agra", "North", "Pending"], ["Kochi", "South", "200"])],
        [md(["North zone"] * 3, ["Agra", "North", "Pending"], ["Kochi", "South", "200"])],
        [EMPTY, md(["", "", "500"])],
    ],
)
def test_fr_tsq_06_a_table_whose_rest_is_apart_is_not_stored(rest: list[str]) -> None:
    out = extract_tables(doc(("table", CITIES), *(("table", r) for r in rest)), 100)
    assert out.tables == []


def test_fr_tsq_06_the_rest_of_an_unreadable_table_is_not_stored() -> None:
    two_level = md(
        ["Region", "2024", "2024"],
        ["Name", "Budget", "Actual"],
        ["Ann", "1", "2"],
        ["Bob", "3", "4"],
    )
    rest = md(["Name", "Budget", "Actual"], ["Cy", "5", "6"], ["Di", "7", "8"])
    out = extract_tables(doc(("table", two_level), ("table", rest)), 100)
    assert (out.tables, out.skipped) == ([], 1)
    apart = extract_tables(doc(("table", two_level), ("text", "Next year"), ("table", rest)), 100)
    assert len(apart.tables) == 1


def test_fr_tsq_06_other_tables_after_a_gap_or_of_another_width_are_kept() -> None:
    words = md(["Term", "Meaning"], ["EDD", "Enhanced"], ["CDD", "Standard"])
    title = md(["FY2024"])
    titled = md(["Limits", "Limits"], ["Code", "Limit"], ["x", "3"], ["y", "4"])
    for second in ([titled], [words], [title, CITIES], [EMPTY, titled], [title, words]):
        out = extract_tables(doc(("table", CITIES), *(("table", t) for t in second)), 100)
        assert len(out.tables) == 2, second
    both = extract_tables(doc(("table", words), ("table", title), ("table", words)), 100).tables
    assert [t.caption for t in both] == ["", "FY2024"]
    upper = md(["CITY", "REGION", "AMOUNT"], ["Agra", "North", "100"])
    (joined,) = extract_tables(doc(("table", CITIES), ("table", upper)), 100).tables
    assert len(joined.rows) == 3


def test_fr_tsq_05_totals_are_not_data_rows() -> None:
    one = md(["Product", "Amount"], ["Home", "5"], ["**Total (INR)**", "5"])
    out = extract_tables(doc(("table", one)), 100)
    assert (out.tables, out.skipped) == ([], 1)


def test_fr_tsq_04_a_very_long_number_is_text() -> None:
    assert parse_number("9" * 5000) is None


def test_fr_tsq_09_long_values_are_not_offered_cut() -> None:
    t = md(["Rule", "Note"], ["a", "x" * 61], ["b", "short"])
    (out,) = extract_tables(doc(("table", t)), 100).tables
    assert (out.columns[1].samples, out.columns[1].distinct) == (["short"], 2)


@pytest.mark.parametrize("again", ["Loans FY24", "Loans FY24 (continued)"])
def test_fr_tsq_06_a_title_repeated_on_the_next_page_is_not_a_title_of_its_own(again: str) -> None:
    head = ["City", "Region", "Amount"]
    first = md(["Loans FY24"] * 3, head, ["Pune", "West", "500"], ["Goa", "West", "300"])
    more = [head, ["Agra", "North", "100"], ["Kochi", "South", "200"]]
    for rest in ([md([again] * 3, *more)], [md([again]), md(*more)]):
        out = extract_tables(doc(("table", first), *(("table", r) for r in rest)), 100)
        assert out.tables == []


def test_fr_tsq_02_a_column_without_a_name_is_not_a_title() -> None:
    out = extract_tables(doc(("table", md(["", "Headcount"], ["Pune", "19"], ["Goa", "7"]))), 9)
    assert (out.tables, out.skipped) == ([], 1)
    assert parse_number("(-5)") is None
