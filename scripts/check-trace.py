#!/usr/bin/env python3
"""Trace check: requirement IDs <-> tasks <-> evidence. Stdlib only.

Usage: check-trace.py [specs_dir]   (default .project/specs)
For every spec with Status Approved or Implemented, fails if:
  - an FR/NFR/BR/AC ID has no task listing it under Covers:
  - a task covers an ID not defined in its spec
  - a [x] task has an empty Evidence: field
  - spec is Implemented while any task is not [x]
"""
import re
import sys
from pathlib import Path

REQ_DEF = re.compile(r"^\s*-\s+((?:FR|NFR|BR|AC)-[A-Z]{2,5}-\d{2,})\b", re.M)
REQ_REF = re.compile(r"\b(?:FR|NFR|BR|AC)-[A-Z]{2,5}-\d{2,}\b")
TASK = re.compile(r"^- \[([ ~x!])\] ([A-Z][A-Za-z0-9-]*/[a-z0-9]+(?:-[a-z0-9]+)*/\d{3,})(?=\s|$)")  # D-0023
FIELD = re.compile(r"^\s+- (Covers|Evidence):\s*(.*)$")


def parse_tasks(text):
    tasks, cur = [], None
    for line in text.splitlines():
        m = TASK.match(line)
        if m:
            cur = {"mark": m.group(1), "id": m.group(2), "covers": [], "evidence": ""}
            tasks.append(cur)
            continue
        f = FIELD.match(line)
        if f and cur:
            if f.group(1) == "Covers":
                cur["covers"] = REQ_REF.findall(f.group(2))
            else:
                cur["evidence"] = f.group(2).strip()
    return tasks


def check(spec_dir):
    errs = []
    spec = (spec_dir / "spec.md").read_text()
    st = re.search(r"^Status:\s*(\w+)", spec, re.M)
    status = st.group(1) if st else "MISSING"
    if status not in ("Approved", "Implemented"):
        return status, errs
    tasks_file = spec_dir / "tasks.md"
    if not tasks_file.exists():
        return status, [f"{spec_dir.name}: status {status} but tasks.md missing"]
    defined = set(REQ_DEF.findall(spec))
    tasks = parse_tasks(tasks_file.read_text())
    covered = {i for t in tasks for i in t["covers"]}
    for i in sorted(defined - covered):
        errs.append(f"{spec_dir.name}: {i} not covered by any task")
    for t in tasks:
        for i in t["covers"]:
            if i not in defined:
                errs.append(f"{spec_dir.name}: task {t['id']} covers unknown {i}")
        if t["mark"] == "x" and not t["evidence"]:
            errs.append(f"{spec_dir.name}: task {t['id']} is [x] with empty Evidence")
        if status == "Implemented" and t["mark"] != "x":
            errs.append(f"{spec_dir.name}: Implemented but task {t['id']} is [{t['mark']}]")
    return status, errs


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".project/specs")
    specs = sorted(d for d in root.iterdir() if d.is_dir() and d.name != "_template" and (d / "spec.md").exists())
    all_errs = []
    for d in specs:
        status, errs = check(d)
        print(f"  {d.name}: {status}{' - ' + str(len(errs)) + ' error(s)' if errs else ''}")
        all_errs += errs
    for e in all_errs:
        print(f"FAIL {e}")
    print(f"trace check: {len(specs)} spec(s), {len(all_errs)} error(s)")
    return 1 if all_errs else 0


if __name__ == "__main__":
    sys.exit(main())
