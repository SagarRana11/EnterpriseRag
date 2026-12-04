#!/usr/bin/env python3
"""Fail when a backend module imports another module's internals (NFR-FND-02, C-ARCH-1/2).

A module under app/modules/<name>/ may import another module only via its `service` or
`schemas` (submodules included). Stdlib only.
Static import statements only: attribute access (`from app import modules`) and importlib
are not detected. app/core may not import any module (D-0026); other code outside
app/modules/ (main.py, worker.py wiring) is not checked.
Usage: check-boundaries.py [APP_DIR]   (default backend/app)
"""
import ast
import sys
from pathlib import Path

PUBLIC = {"service", "schemas"}


CORE = "core"


def module_of(path, app):
    parts = path.relative_to(app).parts
    if parts[0] == CORE:
        return CORE
    return parts[1] if len(parts) > 2 and parts[0] == "modules" else None


def dotted(path, app):
    rel = path.relative_to(app.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return parts


def imported_names(tree, path, app):
    """Yield (lineno, absolute dotted target) for every import, resolving relative ones."""
    pkg = dotted(path, app)
    if path.name != "__init__.py":
        pkg = pkg[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - node.level + 1] if node.level > 1 else pkg
                prefix = ".".join(base + ([node.module] if node.module else []))
            else:
                prefix = node.module or ""
            for alias in node.names:
                yield node.lineno, f"{prefix}.{alias.name}" if alias.name != "*" else prefix


def violations(app):
    app = app.resolve()
    pkg = app.name
    for path in sorted(app.rglob("*.py")):
        own = module_of(path, app)
        if own is None:
            continue
        try:
            tree = ast.parse(path.read_text(), filename=str(path))
        except SyntaxError as exc:
            yield f"{path}:{exc.lineno}: syntax error, cannot check imports"
            continue
        for lineno, target in sorted(imported_names(tree, path, app)):
            parts = target.split(".")
            if parts[:2] != [pkg, "modules"] or len(parts) < 3 or parts[2] == own:
                continue
            if own == CORE:
                yield f"{path}:{lineno}: core imports '{target}'; core must not depend on modules (D-0026)"
            elif len(parts) < 4 or parts[3] not in PUBLIC:
                yield f"{path}:{lineno}: module '{own}' imports '{target}'; use {parts[2]}.service or {parts[2]}.schemas"


def main():
    app = Path(sys.argv[1] if len(sys.argv) > 1 else "backend/app")
    if not (app / "modules").is_dir():
        print(f"boundary check: no modules/ under {app}", file=sys.stderr)
        return 2
    bad = list(violations(app))
    for line in bad:
        print(line)
    print(f"boundary check: {len(bad)} violation(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
