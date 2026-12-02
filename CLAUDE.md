@AGENTS.md

## Claude-specific notes
- Run the Evaluator role as a fresh-context `general-purpose` subagent (see `.project/workflows/feature.md`); it needs Bash to re-run verification, so do not use read-only reviewer agent types.
