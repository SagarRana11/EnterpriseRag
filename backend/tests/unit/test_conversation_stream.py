"""Conversation stream robustness (spec 008 edge cases): a client that leaves mid-stream gets an
`interrupted` assistant row; an unexpected agent error yields an SSE error, no crash."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import anyio

from app.modules.agent.schemas import AgentEvent, StepEvent, TokenEvent, TurnInput
from app.modules.auth.schemas import CurrentUser
from app.modules.conversation.schemas import MessageStatus
from app.modules.conversation.service import ConversationService
from tests.unit.ai_fakes import FakeLLM
from tests.unit.settings_fakes import make_settings

USER = CurrentUser(
    id=uuid.uuid4(), email="u@x.io", role="user", tenant_id=uuid.uuid4(), must_change_password=False
)
CID = uuid.uuid4()


class SlowAgent:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]:
        yield StepEvent(name="answering")
        yield TokenEvent(text="Partial ")
        if self.fail:
            raise RuntimeError("graph bug")
        await anyio.sleep(10)
        yield TokenEvent(text="never")


class RecordingService(ConversationService):
    def __init__(self, agent: Any) -> None:
        super().__init__(sessions=None, agent=agent, llm=FakeLLM(), settings=make_settings())  # type: ignore[arg-type]
        self.saved: list[tuple[str, str]] = []

    async def _save_interrupted(self, user: CurrentUser, cid: uuid.UUID, text: str) -> None:
        await anyio.sleep(0)  # an await that a non-shielded cancel would abort
        self.saved.append((MessageStatus.INTERRUPTED.value, text))

    async def _refresh_summary(self, user: CurrentUser, cid: uuid.UUID) -> None:
        return None


TURN = TurnInput(tenant_id=USER.tenant_id, message="q")


def test_edge_client_disconnect_saves_interrupted() -> None:
    svc = RecordingService(SlowAgent())

    async def main() -> None:
        async with anyio.create_task_group() as tg:

            async def consume() -> None:
                async for _ in svc.stream_turn(USER, CID, TURN):
                    pass

            tg.start_soon(consume)
            await anyio.sleep(0.05)
            tg.cancel_scope.cancel()

    anyio.run(main)
    assert svc.saved == [("interrupted", "Partial ")]


def test_edge_agent_error_yields_sse_error() -> None:
    svc = RecordingService(SlowAgent(fail=True))

    async def main() -> list[str]:
        return [chunk async for chunk in svc.stream_turn(USER, CID, TURN)]

    chunks = anyio.run(main)
    assert chunks[-1].startswith("event: error")
    assert svc.saved == [("interrupted", "Partial ")]
