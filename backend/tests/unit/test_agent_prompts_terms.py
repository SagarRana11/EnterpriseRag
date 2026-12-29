"""Rewrite prompts must keep the user's key terms (bike -> bicycle drift)."""

import pytest

from app.modules.agent import prompts


@pytest.mark.parametrize(
    "template",
    [
        prompts.PLAN_SYSTEM.format(n=3),
        prompts.EXPAND_SYSTEM.format(n=2),
        prompts.HYDE_SYSTEM,
        prompts.REFORMULATE_SYSTEM.format(n=3),
        prompts.ROUTE_REWRITE,
    ],
)
def test_rewrite_prompts_keep_key_terms(template: str) -> None:
    assert prompts.KEEP_TERMS in template
    assert "synonyms" not in template
    assert "different words" not in template


def test_hyde_prompt_still_asks_for_passage_only() -> None:
    assert prompts.HYDE_SYSTEM.endswith(". Reply with the passage only.")
