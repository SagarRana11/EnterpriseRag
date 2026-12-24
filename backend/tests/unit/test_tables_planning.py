"""Spec 018, ADR-0010: only a checked plan over known columns becomes a query."""

import uuid

import pytest

from app.modules.tables.planning import (
    CheckedPlan,
    PlanRejected,
    TablePlan,
    check_plan,
    describe_tables,
    summary,
)
from app.modules.tables.schemas import ColumnType, TableColumn, TableInfo

TABLE = TableInfo(
    id=uuid.uuid4(), tenant_id=uuid.uuid4(), document_id=uuid.uuid4(), version_id=uuid.uuid4(),
    version=1, department_ids=[], title="Register", filename="r.xlsx", caption="INR crore",
    section=["Sheet: Branches"], page=1, row_count=3,
    columns=[
        TableColumn(key="c0", name="Branch", type=ColumnType.TEXT, distinct=9, samples=["Pune"]),
        TableColumn(key="c1", name="Home loan", type=ColumnType.NUMBER),
        TableColumn(key="c2", name="30+ DPD %", type=ColumnType.NUMBER, unit="%"),
        TableColumn(key="c3", name="From", type=ColumnType.DATE),
    ],
)  # fmt: skip


def check(**plan: object) -> CheckedPlan:
    out = check_plan(TablePlan.model_validate({"table": 1, **plan}), [TABLE], 50)
    assert out is not None
    return out


def test_ac_tsq_04_a_valid_plan_uses_our_keys_and_typed_values() -> None:
    p = check(
        filters=[
            {"column": "home LOAN", "op": "gt", "values": ["INR 1,000"]},
            {"column": "from", "op": "gte", "values": ["1 Nov 2026"]},
        ],
        group_by=["Branch"],
        aggregates=[{"fn": "sum", "column": "Home loan"}],
        order_by="sum(Home loan)",
        descending=True,
        limit=5,
    )
    assert [(f.column.key, f.values) for f in p.filters] == [
        ("c1", (1000,)),
        ("c3", ("2026-11-01",)),
    ]
    assert ([c.key for c in p.columns], p.order, p.limit) == (["c0"], 1, 5)
    assert summary(p).startswith('Calculation: sum of "Home loan". for each "Branch". Filter: ')


@pytest.mark.parametrize(
    ("plan", "reason"),
    [
        ({"table": 2}, "no table 2"),
        ({"columns": ["cells; DROP TABLE users"]}, "does not exist"),
        ({"filters": [{"column": "Branch", "op": "gt", "values": ["a"]}]}, "is text"),
        ({"filters": [{"column": "Home loan", "op": "eq", "values": ["0 OR 1=1"]}]}, "a number"),
        ({"filters": [{"column": "Home loan", "op": "contains", "values": ["1"]}]}, "needs text"),
        ({"filters": [{"column": "Home loan", "op": "gt", "values": ["1", "2"]}]}, "one value"),
        ({"filters": [{"column": "From", "op": "gt", "values": ["soon"]}]}, "a date"),
        ({"filters": [{"column": "30+ DPD %", "op": "gt", "values": ["INR 5"]}]}, "is in %"),
        ({"filters": [{"column": "Branch", "op": "eq", "values": []}]}, "no value"),
        ({"aggregates": [{"fn": "sum", "column": "Branch"}]}, "not a number"),
        ({"aggregates": [{"fn": "max", "column": "Branch"}]}, "is text"),
    ],
)
def test_ac_tsq_04_invalid_plans_are_rejected(plan: dict[str, object], reason: str) -> None:
    with pytest.raises(PlanRejected, match=reason):
        check(**plan)


def test_fr_tsq_10_defaults() -> None:
    assert check_plan(TablePlan(table=0), [TABLE], 50) is None
    everything = check(limit=0)
    assert (len(everything.columns), everything.limit) == (4, 50)
    assert check(limit=9999).limit == 50
    grouped = check(group_by=["Branch"])
    assert [a.fn.value for a in grouped.aggregates] == ["count"]
    hidden = check(columns=["Branch"], order_by="30+ DPD %")
    assert getattr(hidden.order, "key", None) == "c2"


def test_plan_values_given_as_numbers_are_accepted() -> None:
    plan = TablePlan.model_validate(
        {"table": 1, "filters": [{"column": "Home loan", "op": "gt", "values": 90}]}
    )
    assert plan.filters[0].values == ["90"]


def test_the_prompt_lists_columns_with_types_and_examples() -> None:
    text = describe_tables([TABLE])
    assert "Table 1: INR crore" in text
    assert '"Branch" (text; for example: "Pune")' in text
    assert '"30+ DPD %" (number, unit %)' in text


REGIONS = TABLE.model_copy(
    update={
        "columns": [
            *TABLE.columns,
            TableColumn(
                key="c4",
                name="Region",
                type=ColumnType.TEXT,
                distinct=3,
                samples=["South", "West", "Home loan"],
            ),
        ]
    }
)


def ask(question: str, **plan: object) -> CheckedPlan:
    raw = TablePlan.model_validate({"table": 1, "aggregates": [{"fn": "count"}], **plan})
    out = check_plan(raw, [REGIONS], 50, question)
    assert out is not None
    return out


def test_fr_tsq_11_a_condition_dropped_by_the_llm_is_caught() -> None:
    with pytest.raises(PlanRejected, match='names "South"'):
        ask("How many branches are in the south region?")
    south = [{"column": "Region", "op": "eq", "values": ["South"]}]
    assert ask("How many branches are in the south region?", filters=south).filters
    assert ask("Is south larger than west?", group_by=["Region"]).columns
    # Part of a word, a value that is also a column name, and a column known only by examples.
    assert ask("How many southern branches give a home loan in Pune?")


def test_the_row_holding_the_highest_value_is_returned_not_only_the_value() -> None:
    p = check(aggregates=[{"fn": "max", "column": "Home loan"}])
    assert (p.aggregates, len(p.columns), p.descending) == ((), 4, True)
    assert 'Sorted by "Home loan", highest first' in summary(p)


def test_an_aggregate_without_a_column_uses_the_only_listed_one() -> None:
    p = check(columns=["Home loan"], aggregates=[{"fn": "sum"}])
    assert p.aggregates[0].column == TABLE.columns[1]
    with pytest.raises(PlanRejected, match="needs a column"):
        check(columns=["Home loan", "Branch"], aggregates=[{"fn": "sum"}])
