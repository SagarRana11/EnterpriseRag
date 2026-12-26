"""Conversation stream robustness (spec 008 edge cases): a client that leaves mid-stream gets an
`interrupted` assistant row; an unexpected agent error yields an SSE error, no crash."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import anyio

from app.modules.agent.schemas import (
    AgentEvent,
    DoneEvent,
    Intent,
    Outcome,
    StepEvent,
    TokenEvent,
    TurnInput,
)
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


def test_summary_refresh_runs_after_stream_and_once_per_conversation() -> None:
    """Latency (D-0110): the stream ends without waiting for the summary refresh; a refresh
    already running for the conversation is not doubled; aclose waits for it."""

    class SlowRefresh(RecordingService):
        def __init__(self) -> None:
            super().__init__(SlowAgent(fail=True))
            self.release = asyncio.Event()
            self.started = 0
            self.finished = 0

        async def _refresh_summary(self, user: CurrentUser, cid: uuid.UUID) -> None:
            self.started += 1
            await self.release.wait()
            self.finished += 1

    async def main() -> SlowRefresh:
        svc = SlowRefresh()
        for _ in range(2):
            async for _chunk in svc.stream_turn(USER, CID, TURN):
                pass
        await asyncio.sleep(0)
        assert svc.started == 1 and svc.finished == 0  # stream did not wait; no second refresh
        svc.release.set()
        await svc.aclose()
        return svc

    svc = asyncio.run(main())
    assert svc.finished == 1


class DoneAgent:
    async def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]:
        yield TokenEvent(text="नमस्ते")
        yield DoneEvent(intent=Intent.KNOWLEDGE, outcome=Outcome.ANSWERED, answer="नमस्ते")


class SlowSaveService(RecordingService):
    async def _save(self, user: Any, cid: Any, done: DoneEvent, status: Any) -> uuid.UUID:
        await anyio.sleep(0.05)
        self.saved.append((status.value, done.answer))
        return uuid.uuid4()


def test_edge_client_leaving_during_the_save_keeps_the_answer() -> None:
    svc = SlowSaveService(DoneAgent())
    chunks: list[str] = []

    async def main() -> None:
        async with anyio.create_task_group() as tg:

            async def consume() -> None:
                async for chunk in svc.stream_turn(USER, CID, TURN):
                    chunks.append(chunk)

            tg.start_soon(consume)
            await anyio.sleep(0.02)
            tg.cancel_scope.cancel()

    anyio.run(main)
    assert svc.saved == [("complete", "नमस्ते")]
    assert "नमस्ते" in chunks[0]  # not escaped: a trace of such text stays under its size limit
