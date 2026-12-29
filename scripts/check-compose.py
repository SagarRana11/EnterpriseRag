#!/usr/bin/env python3
"""Fail when a core Compose service lacks a memory limit or the limits sum above 10 GiB (D-0044)
(AC-FND-15, NFR-FND-05). Profile services (observability, monitoring) are opt-in and not
counted. Stdlib only.
Usage: check-compose.py [CONFIG_JSON]   (default: runs `docker compose --env-file .env.example
config --format json` in the repo root; pass a file to check resolved config offline)
"""
import json
import subprocess
import sys
from pathlib import Path

BUDGET = 10 * 1024**3


def check(config):
    errors, total = [], 0
    for name, svc in sorted(config["services"].items()):
        limit = svc.get("mem_limit") or svc.get("deploy", {}).get("resources", {}).get(
            "limits", {}
        ).get("memory")
        if not limit:
            errors.append(f"{name}: no mem_limit")
            continue
        try:
            total += int(limit)
        except (TypeError, ValueError):
            errors.append(f"{name}: unparsable mem_limit {limit!r} (expected bytes)")
    if total > BUDGET:
        errors.append(f"core memory limits sum {total / 1024**3:.2f} GiB > 10 GiB")
    return errors, total


def main(argv):
    if len(argv) > 1:
        raw = Path(argv[1]).read_text()
    else:
        root = Path(__file__).resolve().parent.parent
        raw = subprocess.run(
            ["docker", "compose", "--env-file", ".env.example", "config", "--format", "json"],
            cwd=root, check=True, capture_output=True, text=True,
        ).stdout
    errors, total = check(json.loads(raw))
    for err in errors:
        print(f"compose check: {err}")
    print(f"compose check: core memory {total / 1024**3:.2f} GiB, {len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
