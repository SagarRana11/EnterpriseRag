"""AC-FND-15, AC-ING-12: core Compose services have memory limits summing to <= 10 GiB (D-0044)."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check-compose.py"
GIB = 1024**3


def _run(
    tmp_path: Path, services: dict[str, dict[str, object]]
) -> subprocess.CompletedProcess[str]:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"services": services}))
    return subprocess.run(  # noqa: S603  # fixed script path
        [sys.executable, str(SCRIPT), str(config)], capture_output=True, text=True, check=False
    )


def test_ac_fnd_15_ac_ing_12_within_budget_passes(tmp_path: Path) -> None:
    result = _run(tmp_path, {"a": {"mem_limit": str(6 * GIB)}, "b": {"mem_limit": str(4 * GIB)}})
    assert result.returncode == 0, result.stdout
    assert "10.00 GiB, 0 error(s)" in result.stdout


def test_ac_fnd_15_ac_ing_12_over_budget_fails(tmp_path: Path) -> None:
    result = _run(tmp_path, {"a": {"mem_limit": str(10 * GIB)}, "b": {"mem_limit": "1"}})
    assert result.returncode == 1
    assert "> 10 GiB" in result.stdout


def test_ac_fnd_15_missing_limit_fails(tmp_path: Path) -> None:
    result = _run(tmp_path, {"a": {"mem_limit": str(GIB)}, "nolimit": {}})
    assert result.returncode == 1
    assert "nolimit: no mem_limit" in result.stdout


def test_ac_fnd_15_deploy_limit_accepted(tmp_path: Path) -> None:
    svc: dict[str, object] = {"deploy": {"resources": {"limits": {"memory": str(GIB)}}}}
    assert _run(tmp_path, {"a": svc}).returncode == 0


def test_ac_fnd_15_unparsable_limit_reported(tmp_path: Path) -> None:
    result = _run(tmp_path, {"a": {"mem_limit": "1g"}})
    assert result.returncode == 1
    assert "a: unparsable mem_limit '1g'" in result.stdout
