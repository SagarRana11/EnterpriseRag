"""AC-FND-01: each ADR-0001 module package exists with api/service/schemas; app imports cleanly."""

import importlib
from pathlib import Path

import pytest

MODULES = ["auth", "ingestion", "retrieval", "agent", "conversation", "guardrails", "evaluation"]


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize("part", ["api", "service", "schemas"])
def test_ac_fnd_01_module_has_part(module: str, part: str) -> None:
    mod = importlib.import_module(f"app.modules.{module}.{part}")
    expected = Path(__file__).parents[2] / "app" / "modules" / module / f"{part}.py"
    assert mod.__file__ is not None
    assert Path(mod.__file__).resolve() == expected.resolve()


def test_ac_fnd_01_app_imports_and_is_fastapi() -> None:
    from fastapi import FastAPI

    from app.main import app

    assert isinstance(app, FastAPI)
