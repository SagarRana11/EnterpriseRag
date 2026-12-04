"""AC-FND-10: a cross-module internal import fails the boundary check (NFR-FND-02)."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "check-boundaries.py"


def _run(app: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  # fixed script path
        [sys.executable, str(SCRIPT), str(app)], capture_output=True, text=True, check=False
    )


def _tree(tmp_path: Path, source: str, file: str = "app/modules/auth/service.py") -> Path:
    for mod in ("auth", "retrieval"):
        pkg = tmp_path / "app" / "modules" / mod
        pkg.mkdir(parents=True, exist_ok=True)
        for name in ("__init__", "service", "schemas", "repository"):
            (pkg / f"{name}.py").write_text("")
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "modules" / "__init__.py").write_text("")
    (tmp_path / "app" / "core").mkdir(exist_ok=True)
    (tmp_path / file).write_text(source)
    return tmp_path / "app"


def test_ac_fnd_10_real_codebase_passes() -> None:
    result = _run(ROOT / "backend" / "app")
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "source",
    [
        "from app.modules.retrieval.repository import x\n",
        "import app.modules.retrieval.repository\n",
        "from app.modules.retrieval import repository\n",
        "import app.modules.retrieval\n",
        "from ..retrieval import repository\n",
        "from ..retrieval.repository import x\n",
        "def f():\n    from app.modules.retrieval.repository import x\n",
    ],
)
def test_ac_fnd_10_internal_import_fails(tmp_path: Path, source: str) -> None:
    result = _run(_tree(tmp_path, source))
    assert result.returncode == 1, result.stdout
    assert "module 'auth' imports 'app.modules.retrieval" in result.stdout


@pytest.mark.parametrize(
    "source",
    [
        "from app.modules.retrieval.service import x\n",
        "from app.modules.retrieval.schemas import X\n",
        "from app.modules.retrieval import service, schemas\n",
        "import app.modules.retrieval.service\n",
        "from ..retrieval import schemas\n",
        "from .repository import x\n",
        "from app.modules.auth.repository import x\n",
        "from app.core.config import Settings\n",
    ],
)
def test_ac_fnd_10_allowed_imports_pass(tmp_path: Path, source: str) -> None:
    result = _run(_tree(tmp_path, source))
    assert result.returncode == 0, result.stdout


def test_ac_fnd_10_code_outside_modules_is_not_checked(tmp_path: Path) -> None:
    app = _tree(tmp_path, "")
    (app / "main.py").write_text("from app.modules.retrieval.repository import x\n")
    assert _run(app).returncode == 0


def test_ac_fnd_10_syntax_error_reported(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path, "def broken(:\n"))
    assert result.returncode == 1
    assert "syntax error" in result.stdout


@pytest.mark.parametrize(
    "source",
    ["from app.modules.retrieval.service import f\n", "from ..modules.auth import schemas\n"],
)
def test_ac_fnd_10_core_must_not_import_modules(tmp_path: Path, source: str) -> None:
    # D-0026
    result = _run(_tree(tmp_path, source, file="app/core/x.py"))
    assert result.returncode == 1, result.stdout
    assert "core imports" in result.stdout
