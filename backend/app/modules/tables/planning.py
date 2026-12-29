"""Question to checked query plan (FR-TSQ-10, FR-TSQ-11, ADR-0010). The LLM fills `TablePlan`;
`check_plan` accepts only our own column keys, known operators and values of the right type.
No SQL text ever comes from the LLM, the user or a document."""

import enum
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.modules.tables.extract import parse_date, parse_number
from app.modules.tables.schemas import ColumnType, TableColumn, TableInfo


class Op(enum.StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    CONTAINS = "contains"


class Fn(enum.StrEnum):
    SUM = "sum"
    AVG = "avg"
    MIN = "min"
    MAX = "max"
    COUNT = "count"


class PlanFilter(BaseModel):
    column: str
    op: Op
    values: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("values", mode="before")
    @classmethod
    def _as_strings(cls, value: Any) -> Any:
        items = value if isinstance(value, list) else [value]
        return [v if isinstance(v, str) else str(v) for v in items]


class PlanAggregate(BaseModel):
    fn: Fn
    column: str = ""


class TablePlan(BaseModel):
    """What the LLM returns. `table` 0 means none of the tables can answer."""

    table: int = 0
    columns: list[str] = Field(default_factory=list, max_length=30)
    filters: list[PlanFilter] = Field(default_factory=list, max_length=10)
    group_by: list[str] = Field(default_factory=list, max_length=5)
    aggregates: list[PlanAggregate] = Field(default_factory=list, max_length=10)
    order_by: str = ""
    descending: bool = False
    limit: int = 50


class PlanRejected(ValueError):
    """The message goes back to the LLM once; it may hold column names, so it is never logged."""


@dataclass(frozen=True)
class CheckedFilter:
    column: TableColumn
    op: Op
    values: tuple[str | float | int, ...]


@dataclass(frozen=True)
class CheckedAggregate:
    fn: Fn
    column: TableColumn | None  # None: count rows


@dataclass(frozen=True)
class CheckedPlan:
    table: TableInfo
    columns: tuple[TableColumn, ...]  # shown columns, or group columns when aggregating
    filters: tuple[CheckedFilter, ...]
    aggregates: tuple[CheckedAggregate, ...]
    # Index into columns + aggregates, or a column that is not shown.
    order: int | TableColumn | None
    descending: bool
    limit: int


_EXTREME_ROWS = 3  # shows a tie
_NOISE = re.compile(r"[^0-9a-z%+]+")


def _key(name: str) -> str:
    return _NOISE.sub(" ", name.casefold()).strip()


def _column(table: TableInfo, name: str) -> TableColumn:
    exact = [c for c in table.columns if c.name.casefold() == name.strip().casefold()]
    loose = exact or [c for c in table.columns if _key(c.name) == _key(name)]
    if len(loose) != 1:
        known = ", ".join(f'"{c.name}"' for c in table.columns)
        raise PlanRejected(f'Column "{name[:80]}" does not exist. Columns: {known}.')
    return loose[0]


def _filter(table: TableInfo, f: PlanFilter) -> CheckedFilter:
    column = _column(table, f.column)
    if not f.values:
        raise PlanRejected(f'The filter on "{column.name}" has no value.')
    many = f.op in (Op.EQ, Op.NE, Op.CONTAINS)
    if not many and len(f.values) != 1:
        raise PlanRejected(f'"{f.op.value}" on "{column.name}" takes one value.')
    if column.type == ColumnType.TEXT and not many:
        raise PlanRejected(f'"{column.name}" is text; use eq, ne or contains.')
    if column.type != ColumnType.TEXT and f.op == Op.CONTAINS:
        raise PlanRejected(f'"{column.name}" is a {column.type.value}; contains needs text.')
    values: list[str | float | int] = []
    for raw in f.values:
        if column.type == ColumnType.NUMBER:
            number = parse_number(raw)
            if number is None:
                raise PlanRejected(f'"{column.name}" is a number; the filter value is not.')
            if number[1] and column.unit and number[1] != column.unit:
                raise PlanRejected(f'"{column.name}" is in {column.unit}, not {number[1]}.')
            values.append(number[0])
        elif column.type == ColumnType.DATE:
            day = parse_date(raw)
            if day is None:
                raise PlanRejected(f'"{column.name}" is a date; write values as YYYY-MM-DD.')
            values.append(day)
        else:
            values.append(raw)
    return CheckedFilter(column, f.op, tuple(values))


def _aggregate(table: TableInfo, a: PlanAggregate, columns: Sequence[str]) -> CheckedAggregate:
    name = a.column.strip()
    if a.fn == Fn.COUNT and name in ("", "*"):
        return CheckedAggregate(a.fn, None)
    if not name:
        # The local model often names the column in `columns` only; one entry leaves no doubt.
        if len(columns) != 1:
            raise PlanRejected(f'The aggregate "{a.fn.value}" needs a column name.')
        name = columns[0]
    column = _column(table, name)
    if a.fn in (Fn.SUM, Fn.AVG) and column.type != ColumnType.NUMBER:
        raise PlanRejected(f'"{column.name}" is not a number, so {a.fn.value} is not possible.')
    if a.fn in (Fn.MIN, Fn.MAX) and column.type == ColumnType.TEXT:
        raise PlanRejected(f'"{column.name}" is text, so {a.fn.value} is not possible.')
    return CheckedAggregate(a.fn, column)


def _mentions(question: str, value: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(value)}(?!\w)", question, re.IGNORECASE) is not None


def _check_mentioned_values(
    question: str, table: TableInfo, filters: Sequence[CheckedFilter], groups: Sequence[str]
) -> None:
    """FR-TSQ-11: a dropped condition gives a wrong figure that looks right ("how many branches
    in the South" answered with all branches). Only columns whose values are all known are
    checked, and not a value that is also a column name."""
    names = {_key(c.name) for c in table.columns}
    covered = {f.column.key for f in filters} | set(groups)
    for c in table.columns:
        if c.type != ColumnType.TEXT or c.key in covered or len(c.samples) != c.distinct:
            continue
        for value in c.samples:
            if len(value) > 2 and _key(value) not in names and _mentions(question, value):
                raise PlanRejected(
                    f'The question names "{value}", a value of column "{c.name}", but the query '
                    f"does not filter on that column."
                )


def check_plan(
    plan: TablePlan, tables: Sequence[TableInfo], max_rows: int, question: str = ""
) -> CheckedPlan | None:
    """None when the LLM found no fitting table. Raises `PlanRejected`."""
    if plan.table == 0:
        return None
    if not 1 <= plan.table <= len(tables):
        raise PlanRejected(f"There is no table {plan.table}; choose 1 to {len(tables)} or 0.")
    table = tables[plan.table - 1]
    filters = tuple(_filter(table, f) for f in plan.filters)
    groups = tuple(dict.fromkeys(_column(table, g).key for g in plan.group_by))
    by_key = {c.key: c for c in table.columns}
    aggregates = tuple(_aggregate(table, a, plan.columns) for a in plan.aggregates)
    if groups and not aggregates:
        aggregates = (CheckedAggregate(Fn.COUNT, None),)
    _check_mentioned_values(question, table, filters, groups)
    if len(aggregates) == 1 and not groups and aggregates[0].fn in (Fn.MIN, Fn.MAX):
        # The value alone does not say which row holds it, and that is mostly the question.
        extreme = aggregates[0]
        return CheckedPlan(
            table=table,
            columns=tuple(table.columns),
            filters=filters,
            aggregates=(),
            order=extreme.column,
            descending=extreme.fn == Fn.MAX,
            limit=min(_EXTREME_ROWS, max_rows),
        )
    if aggregates:
        columns = tuple(by_key[g] for g in groups)
    else:
        picked = dict.fromkeys(_column(table, c).key for c in plan.columns)
        columns = tuple(by_key[k] for k in picked) or tuple(table.columns)
    return CheckedPlan(
        table=table,
        columns=columns,
        filters=filters,
        aggregates=aggregates,
        order=_order(plan, table, columns, aggregates),
        descending=plan.descending,
        limit=min(plan.limit, max_rows) if plan.limit > 0 else max_rows,
    )


def _order(
    plan: TablePlan,
    table: TableInfo,
    columns: tuple[TableColumn, ...],
    aggregates: tuple[CheckedAggregate, ...],
) -> int | TableColumn | None:
    if not plan.order_by.strip():
        return None
    keys = [c.key for c in columns]
    if not aggregates:
        column = _column(table, plan.order_by)
        return keys.index(column.key) if column.key in keys else column
    # The LLM names the calculated column in many ways ("sum(Total)", "Total", "total sum").
    wanted = _key(plan.order_by)
    for i, c in enumerate(columns):
        if _key(c.name) == wanted:
            return i
    for i, a in enumerate(aggregates):
        if a.column is not None and _key(a.column.name) in wanted:
            return len(columns) + i
    return len(columns)


def describe_tables(tables: Sequence[TableInfo]) -> str:
    out = []
    for n, t in enumerate(tables, start=1):
        where = " > ".join(t.section)
        head = f"Table {n}: {t.caption or where or t.title}\n  document: {t.title}"
        lines = [head + (f"; section: {where}" if where else "") + f"; rows: {t.row_count}"]
        for c in t.columns:
            note = f"{c.type.value}{', unit ' + c.unit if c.unit else ''}"
            if c.samples and c.type != ColumnType.NUMBER:
                label = "values" if len(c.samples) == c.distinct else "for example"
                note += f"; {label}: " + ", ".join(f'"{s}"' for s in c.samples)
            lines.append(f'  - "{c.name}" ({note})')
        out.append("\n".join(lines))
    return "\n\n".join(out)


PLAN_SYSTEM = (
    "You turn a question into one query over ONE of the tables listed below. You do not answer "
    "the question and you do not write SQL. Fill the fields:\n"
    "- table: the number of the table that holds the answer, or 0 when none does.\n"
    "- filters: only conditions the question states. op is one of eq, ne, gt, gte, lt, lte, "
    "contains; values is a list of strings. For text columns copy the value as the table "
    "writes it. Several values in one eq filter mean any of them. 'more than' and 'over' are "
    "gt, 'at least' is gte, 'less than' and 'under' are lt.\n"
    "- aggregates: for totals use sum, for averages avg, for 'how many' count (column empty). "
    "Leave it empty when the question asks for rows or a single row's value.\n"
    "- group_by: columns to calculate per value of, for example per region. For a single "
    "overall figure leave it empty.\n"
    "- columns: the columns to show when there are no aggregates; include the column that "
    "names the row.\n"
    "- order_by, descending, limit: for highest or lowest use order_by with limit; descending "
    "is true for highest.\n"
    "Use column names exactly as listed.\n\n"
)


def summary(plan: CheckedPlan) -> str:
    """The calculation in words, shown with the result so a wrong plan can be noticed."""
    what = [
        "count of rows" if a.column is None else f'{a.fn.value} of "{a.column.name}"'
        for a in plan.aggregates
    ]
    parts = ["Calculation: " + ", ".join(what)] if what else []
    if plan.aggregates and plan.columns:
        parts.append("for each " + ", ".join(f'"{c.name}"' for c in plan.columns))
    words = {
        Op.EQ: "is",
        Op.NE: "is not",
        Op.GT: "is more than",
        Op.GTE: "is at least",
        Op.LT: "is less than",
        Op.LTE: "is at most",
        Op.CONTAINS: "contains",
    }
    conditions = [
        f'"{f.column.name}" {words[f.op]} {" or ".join(str(v) for v in f.values)}'
        for f in plan.filters
    ]
    parts.append("Filter: " + ("; ".join(conditions) or "none, all rows"))
    if plan.order is not None:
        shown = [f'"{c.name}"' for c in plan.columns] + what
        by = shown[plan.order] if isinstance(plan.order, int) else f'"{plan.order.name}"'
        parts.append(f"Sorted by {by}, {'highest' if plan.descending else 'lowest'} first")
    return ". ".join(parts) + "."
