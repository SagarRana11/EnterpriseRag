#!/usr/bin/env python3
"""Enforce append-only decision records (C-AI-7). Stdlib only.

Compares the working tree with a git base ref (default HEAD):
  - every decisions.md row present at base must still exist unchanged;
  - an ADR that was Accepted at base may change only its Status and
    'Supersedes / Superseded by' lines.
Usage: check-append-only.py [base_ref]
"""
import re
import subprocess
import sys
from pathlib import Path

DECISIONS = ".project/decisions.md"
ADR_DIR = "docs/adr"
MUTABLE = re.compile(r"^- (Status|Supersedes / Superseded by):")


def at_base(ref: str, path: str) -> str | None:
    r = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def main() -> int:
    ref = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
    if subprocess.run(["git", "rev-parse", "-q", "--verify", ref], capture_output=True).returncode:
        print(f"append-only check: base {ref} not found, skipped")
        return 0
    errs = []
    old = at_base(ref, DECISIONS)
    if old is not None:
        now = set(Path(DECISIONS).read_text().splitlines())
        for row in old.splitlines():
            if row.startswith("| D-") and row not in now:
                errs.append(f"{DECISIONS}: existing row changed or removed: {row[:60]}...")
    for adr in sorted(Path(ADR_DIR).glob("*.md")):
        old = at_base(ref, str(adr))
        if old is None or not re.search(r"^- Status: Accepted", old, re.M):
            continue
        keep = lambda t: [ln for ln in t.splitlines() if not MUTABLE.match(ln)]  # noqa: E731
        if keep(old) != keep(adr.read_text()):
            errs.append(f"{adr}: Accepted ADR edited beyond Status/Superseded-by; write a new ADR")
    for e in errs:
        print(f"FAIL {e}")
    print(f"append-only check vs {ref}: {len(errs)} error(s)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
