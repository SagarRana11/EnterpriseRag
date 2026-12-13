"""FR-AGT-09 / AC-AGT-08: memory window and rolling summary, with a fake LLM."""

from app.modules.conversation.memory import MemoryMessage, build_memory, refresh_summary
from app.modules.conversation.schemas import Role
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync


def _history(n: int, size: int = 40) -> list[MemoryMessage]:
    return [
        MemoryMessage(i + 1, Role.USER if i % 2 == 0 else Role.ASSISTANT, f"m{i + 1} " + "x" * size)
        for i in range(n)
    ]


def test_ac_agt_08_window_holds_last_six_turns() -> None:
    mem = build_memory(_history(20), "old summary", recent_turns=6)
    assert len(mem.recent) == 12
    assert mem.recent[0].content.startswith("m9 ") and mem.recent[-1].content.startswith("m20 ")
    assert mem.summary == "old summary"


def test_ac_agt_08_short_history_kept_whole() -> None:
    assert len(build_memory(_history(3), None, recent_turns=6).recent) == 3


@sync
async def test_ac_agt_08_no_refresh_under_threshold() -> None:
    llm = FakeLLM(replies=["new"])
    out = await refresh_summary(llm, _history(16), None, 0, recent_turns=6, threshold_tokens=2000)
    assert out is None and llm.calls == []


@sync
async def test_ac_agt_08_refresh_folds_older_messages() -> None:
    llm = FakeLLM(replies=["  new summary "])
    msgs = _history(16, size=400)  # 4 older messages, ~100 tokens each
    out = await refresh_summary(llm, msgs, "prior", 0, recent_turns=6, threshold_tokens=300)
    assert out is not None and out.summary == "new summary" and out.summarized_until == 4
    prompt = llm.calls[0][1][-1].content  # type: ignore[attr-defined]
    assert "prior" in prompt and "m1 " in prompt and "m4 " in prompt and "m5 " not in prompt


@sync
async def test_ac_agt_08_already_summarised_messages_skipped() -> None:
    llm = FakeLLM(replies=["s"])
    out = await refresh_summary(
        llm, _history(16, 400), "s0", 4, recent_turns=6, threshold_tokens=10
    )
    assert out is None


@sync
async def test_fr_agt_09_llm_failure_keeps_old_summary() -> None:
    out = await refresh_summary(
        FakeLLM(fail=True), _history(16, 400), "s0", 0, recent_turns=6, threshold_tokens=10
    )
    assert out is None
