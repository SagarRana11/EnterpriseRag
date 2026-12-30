"""BR-AGT-06: external provider gets redacted text; redactor failure fails closed."""

import pytest

from app.core.ai.llm import ChatMessage, LLMUnavailable
from app.modules.agent.redacting_llm import RedactingLLM
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.retrieval_fakes import FakeTextRedactor


@sync
async def test_br_agt_06_messages_redacted_before_llm() -> None:
    inner = FakeLLM(replies=["ok"])
    llm = RedactingLLM(inner, FakeTextRedactor())
    pieces = [p async for p in llm.stream([ChatMessage("user", "mail me at a@b.com")])]
    assert "".join(pieces) == "ok"
    assert inner.calls[0][1][0].content == "mail me at <EMAIL_ADDRESS#1>"  # type: ignore[attr-defined]


@sync
async def test_br_agt_06_redactor_failure_fails_closed() -> None:
    red = FakeTextRedactor()
    red.fail = True
    inner = FakeLLM()
    with pytest.raises(LLMUnavailable):
        await RedactingLLM(inner, red).complete([ChatMessage("user", "a@b.com")])
    assert inner.calls == []
