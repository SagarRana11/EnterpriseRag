BASE ?= HEAD

.PHONY: verify check-docs check-trace check-links check-append-only

# Single quality gate. Code checks (ruff, mypy, pytest, eslint, vitest, build, audit)
# are added here once the stack is scaffolded.
verify: check-docs

check-docs: check-trace check-links check-append-only

check-trace:
	python3 scripts/check-trace.py .project/specs

check-links:
	python3 scripts/check-links.py .

check-append-only:
	python3 scripts/check-append-only.py $(BASE)
