#!/usr/bin/env python3
"""Fail on broken relative Markdown links in AGENTS.md, CLAUDE.md, README.md, .project/, docs/. Stdlib only.

Links into the frontend repo (D-0028) are skipped when it is not checked out next to this one, as in CI."""
import os
import re
import sys
from pathlib import Path

LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
CODE = re.compile(r"```.*?```|`[^`]*`", re.S)

FRONTEND_DIRS = ("frontend", "RAG_FRONTEND")  # the second is its former name


def in_missing_frontend(root, path):
    return any(
        path.is_relative_to(root.parent / d) and not (root.parent / d).exists() for d in FRONTEND_DIRS
    )


def files(root):
    for name in ("AGENTS.md", "CLAUDE.md", "README.md"):
        if (root / name).exists():
            yield root / name
    for d in (".project", "docs"):
        if (root / d).exists():
            yield from sorted((root / d).rglob("*.md"))


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    bad, n, skipped = [], 0, 0
    for f in files(root):
        text = CODE.sub("", f.read_text())
        for target in LINK.findall(text):
            if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                continue
            n += 1
            path = Path(os.path.normpath(f.parent / target.split("#")[0]))
            if in_missing_frontend(root, path):
                skipped += 1
            elif not path.exists():
                bad.append(f"{f.relative_to(root)} -> {target}")
    for b in bad:
        print(f"FAIL broken link: {b}")
    print(f"link check: {n} relative link(s), {len(bad)} broken, {skipped} skipped (no frontend repo)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
