"""FR-GRD-11: NeMo's LLM is the project `LLM` port (PortChatModel adapter)."""

from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.guardrails.nemo import NemoTopicRail, PortChatModel
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync


@sync
async def test_fr_grd_11_port_chat_model_calls_llm_port() -> None:
    llm = FakeLLM(replies=["No"])
    model = PortChatModel(port=llm)
    out = await model.ainvoke([SystemMessage("rules"), HumanMessage("hi")])
    assert out.content == "No"
    ((kind, msgs),) = llm.calls
    assert kind == "complete"
    assert [(m.role, m.content) for m in msgs] == [("system", "rules"), ("user", "hi")]  # type: ignore[attr-defined]


@sync
async def test_br_grd_01_failed_engine_build_not_retried_every_turn(tmp_path: Path) -> None:
    rail = NemoTopicRail(tmp_path, FakeLLM(), threshold=0.6, self_check=False)  # no config.yml
    with pytest.raises(FileNotFoundError):
        await rail.check("hi")
    with pytest.raises(RuntimeError, match="unavailable"):
        await rail.check("hi")  # within BUILD_RETRY_S: no rebuild
