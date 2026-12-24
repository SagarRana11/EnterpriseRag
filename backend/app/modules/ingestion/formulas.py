"""FR-TSQ-07: values for XLSX formulas saved without one. Files written by tools (not by Excel)
hold formulas only, and Docling reads saved values, so their totals would be lost."""

import io
import re
from datetime import date, time, timedelta
from typing import Any

_RANGE = re.compile(
    r"^=\s*(SUM|AVERAGE|MIN|MAX|COUNT)\(\s*(\$?[A-Z]{1,3}\$?\d+):(\$?[A-Z]{1,3}\$?\d+)\s*\)\s*$",
    re.I,
)
_MAX_CELLS = 100_000
_MAX_CELLS_ALL = 2_000_000  # read for all formulas of one workbook
_MAX_DEPTH = 100


def fill_formulas(data: bytes) -> bytes:
    """The workbook with values in place of simple range formulas, or `data` unchanged when
    every formula already has a value or none can be computed."""
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    formulas = load_workbook(io.BytesIO(data))
    values = load_workbook(io.BytesIO(data), data_only=True)
    budget = [_MAX_CELLS_ALL]
    filled = 0
    for sheet in formulas.worksheets:
        target = values[sheet.title]
        calc = _Calc(sheet, target, budget)
        for row in sheet.iter_rows():
            for cell in row:
                if not _is_formula(cell.value) or target[cell.coordinate].value is not None:
                    continue
                result = calc.value(cell, 0)
                if result is not None:
                    target[cell.coordinate].value = result
                    filled += 1
    if not filled:
        return data
    out = io.BytesIO()
    values.save(out)
    return out.getvalue()


def _is_formula(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("=")


class _Calc:
    def __init__(self, sheet: Any, target: Any, budget: list[int]) -> None:
        self._sheet = sheet
        self._target = target
        self._size = (sheet.max_column, sheet.max_row)
        self._budget = budget  # shared by the sheets of one workbook
        # Each formula once: nested ranges would otherwise multiply the work per level.
        self._done: dict[str, float | int | None] = {}

    def value(self, cell: Any, depth: int) -> float | int | None:
        if cell.coordinate not in self._done:
            self._done[cell.coordinate] = None  # also ends a circle of formulas
            self._done[cell.coordinate] = self._evaluate(cell.value, depth)
        return self._done[cell.coordinate]

    def _evaluate(self, formula: str, depth: int) -> float | int | None:
        from openpyxl.utils import range_boundaries  # type: ignore[import-untyped]

        match = _RANGE.match(formula)
        if match is None or depth > _MAX_DEPTH:
            return None
        fn = match[1].upper()
        left, top, right, bottom = range_boundaries(f"{match[2]}:{match[3]}".replace("$", ""))
        # Cells past the end of the sheet are empty, and reading one creates it in memory.
        right, bottom = min(right, self._size[0]), min(bottom, self._size[1])
        size = max(0, right - left + 1) * max(0, bottom - top + 1)
        if not 0 < size <= min(_MAX_CELLS, self._budget[0]):
            return None
        self._budget[0] -= size
        numbers: list[float | int] = []
        dates = 0
        for row in self._sheet.iter_rows(top, bottom, left, right):
            for cell in row:
                saved = self._target[cell.coordinate]
                value = saved.value
                if saved.data_type == "e":
                    return None
                if value is None and cell.value is not None:
                    # Not text: an array or table formula, which is an object here.
                    value = self.value(cell, depth + 1) if _is_formula(cell.value) else None
                    if value is None:
                        return None  # an unknown input would make the result wrong
                dates += isinstance(value, date | time | timedelta)
                if isinstance(value, int | float) and not isinstance(value, bool):
                    numbers.append(value)
        if fn == "COUNT":
            return len(numbers) + dates
        if dates:
            return None  # Excel would add up day numbers
        if fn == "SUM":
            return _tidy(sum(numbers))
        if not numbers:
            return None
        if fn == "AVERAGE":
            return _tidy(sum(numbers) / len(numbers))
        return min(numbers) if fn == "MIN" else max(numbers)


def _tidy(value: float | int) -> float | int:
    # 284.7 + 28 + 86.4 must not become 399.09999999999997.
    return value if isinstance(value, int) else round(value, 10)
