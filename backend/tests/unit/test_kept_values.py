"""FR-PII-28, FR-PII-29, AC-PII-20, BR-PII-09: which personal data reaches a cloud provider and an
answer. The detection rules are real; the provider records what it was sent."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import pytest
from pydantic import BaseModel

from app.core.ai.llm import ChatMessage, LLMUnavailable
from app.core.guardrails.identifiers import IDENTIFIER, Identifiers
from app.core.guardrails.kept import DocumentVersionRef, KeptValues, current, use
from app.core.guardrails.pii import PresidioTextRedactor
from app.modules.agent.approved import approve_hits
from app.modules.agent.redacting_llm import RedactingLLM
from app.modules.agent.schemas import TokenEvent, TurnInput
from app.modules.agent.service import AgentService
from app.modules.guardrails.models import SecurityEvent
from app.modules.guardrails.schemas import TurnContext
from app.modules.guardrails.service import GuardrailsService
from app.modules.retrieval.schemas import Hit, SearchFilters
from app.modules.retrieval.service import SearchParams, SearchService
from tests.unit.agent_fakes import DOC, FakeSearch, make_hit
from tests.unit.ai_fakes import FakeReranker
from tests.unit.auth_fakes import TENANT, sync
from tests.unit.chunking_fakes import FakeEmbedder, FakeSparse
from tests.unit.name_fakes import ListedNames
from tests.unit.retrieval_fakes import SCOPE, FakeIndexSearch
from tests.unit.retrieval_fakes import hit as index_hit
from tests.unit.test_guardrails_service import FakeInjection, FakeSession, FakeToxicity

NAMES = ("Asha Rao", "Ravi Kumar", "Meena Iyer")
REDACTOR = PresidioTextRedactor(ListedNames(*NAMES))
OLD = uuid.uuid4()


class Cloud:
    """A provider that repeats the identifiers it sees; `reply` builds the answer."""

    model = "cloud"

    def __init__(self, reply: Callable[[str], str], size: int = 4) -> None:
        self.reply = reply
        self.size = size
        self.seen: list[str] = []

    def _answer(self, messages: Sequence[ChatMessage]) -> str:
        text = "\n".join(m.content for m in messages)
        self.seen.append(text)
        return self.reply(text)

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        return self._answer(messages)

    async def complete_json(
        self, messages: Sequence[ChatMessage], schema: Any, max_tokens: int | None = None
    ) -> Any:
        return schema.model_validate_json(self._answer(messages))

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        text = self._answer(messages)
        for i in range(0, len(text), self.size):
            yield text[i : i + self.size]


async def released(
    tenant_id: uuid.UUID, refs: Sequence[DocumentVersionRef]
) -> frozenset[DocumentVersionRef]:
    return frozenset(r for r in refs if r[0] == DOC)


async def down(
    tenant_id: uuid.UUID, refs: Sequence[DocumentVersionRef]
) -> frozenset[DocumentVersionRef]:
    raise OSError("database")


def old_hit(text: str, title: str = "Old") -> Hit:
    hit = make_hit(text, title)
    return hit.model_copy(update={"citation": hit.citation.model_copy(update={"document_id": OLD})})


def user(text: str) -> list[ChatMessage]:
    return [ChatMessage("user", text)]


# --- The provider ---------------------------------------------------------------------------------


@pytest.mark.parametrize("size", range(1, 15))
@sync
async def test_ac_pii_20_identifiers_split_over_pieces_are_put_back(size: int) -> None:
    def reply(text: str) -> str:
        first, second = [m[0] for m in IDENTIFIER.finditer(text)][:2]
        return f"{first} met {second}; 3 < 4, a<b, <PERSON#99> and {first}{second} <"

    cloud = Cloud(reply, size)
    out = [p async for p in RedactingLLM(cloud, REDACTOR).stream(user("Asha Rao, Ravi Kumar"))]
    expected = "Asha Rao met Ravi Kumar; 3 < 4, a<b, <PERSON> and Asha RaoRavi Kumar <"
    assert "".join(out) == expected
    assert not any(n in cloud.seen[0] for n in NAMES)


@pytest.mark.parametrize("end", ["<PERSON#1", "<PERSON#"])
@sync
async def test_fr_pii_29_a_stream_cut_inside_an_identifier_ends_with_a_tag(end: str) -> None:
    out = [p async for p in RedactingLLM(Cloud(lambda _: f"It is {end}", 4), REDACTOR).stream([])]
    assert "".join(out) == "It is <PERSON>"


class Facts(BaseModel):
    people: list[str]
    by_name: dict[str, int] = {}


@sync
async def test_fr_pii_29_json_answers_are_put_back() -> None:
    def reply(text: str) -> str:
        m = IDENTIFIER.search(text)
        assert m
        return json.dumps({"people": [m[0], "x"], "by_name": {m[0]: 1}})

    llm = RedactingLLM(Cloud(reply), REDACTOR)
    out = await llm.complete_json(user("Asha Rao"), Facts)
    assert out == Facts(people=["Asha Rao", "x"], by_name={"Asha Rao": 1})


@sync
async def test_two_calls_without_a_turn_share_nothing() -> None:
    llm = RedactingLLM(Cloud(lambda t: "<PERSON#1>"), REDACTOR)
    assert await llm.complete(user("Asha Rao")) == "Asha Rao"
    assert await llm.complete(user("nobody")) == "<PERSON>"


@sync
async def test_two_turns_at_the_same_time_do_not_mix() -> None:
    async def turn(name: str) -> tuple[str, str]:
        cloud = Cloud(lambda t: "<PERSON#1>")
        kept = KeptValues()
        with use(kept):
            kept.approve([name])
            await asyncio.sleep(0)
            sent = await RedactingLLM(cloud, REDACTOR).complete(user("Asha Rao, Ravi Kumar"))
        return cloud.seen[0], sent

    a, b = await asyncio.gather(turn("Asha Rao"), turn("Ravi Kumar"))
    assert a == ("Asha Rao, <PERSON#1>", "Ravi Kumar")
    assert b == ("<PERSON#1>, Ravi Kumar", "Asha Rao")
    assert current() is None


# --- What is approved -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value", "approved"),
    [
        ("Asha Rao is here", "asha  rao", True),
        ("Asha\nRao is here", "Asha Rao", True),
        ("| Asha Rao | 3 |", "Rao", True),
        ("Asha Raonic is here", "Asha Rao", False),
        ("call 98765 43210", "8765 43210", False),
        ("", "Asha", False),
        ("a.b@c.com", "a.b@c.com", True),
        ("axb@c.com", "a.b@c.com", False),
        ("anything", " ", False),
    ],
)
def test_fr_pii_28_a_value_must_stand_there_as_a_whole(
    text: str, value: str, approved: bool
) -> None:
    kept = KeptValues()
    kept.approve([text])
    assert kept.approves(value) is approved


@sync
async def test_a_graph_hit_does_not_approve_the_title_of_another_document() -> None:
    hit = make_hit("- X (File of Meena Iyer) is part of Y\n\nAsha Rao signed X")
    hit = hit.model_copy(update={"own_text": "Asha Rao signed X"})
    kept = KeptValues()
    with use(kept):
        await approve_hits(released, TENANT, [hit])
    assert kept.approves("Asha Rao") and not kept.approves("Meena Iyer")
    assert "own_text" not in hit.model_dump()


# --- A whole turn ---------------------------------------------------------------------------------


def _guard() -> GuardrailsService:
    store: list[SecurityEvent] = []
    sessions: Any = lambda: FakeSession(store, False)  # noqa: E731
    return GuardrailsService(
        sessions=sessions,
        injection=FakeInjection(),
        toxicity=FakeToxicity(),
        redactor=REDACTOR,
        timeout_s=5.0,
        system_prompts=(),
    )


async def ask(
    cloud: Cloud, hits: list[Hit], reviewed: Any = released, own_tasks: bool = False
) -> tuple[str, str]:
    """(what was streamed, the stored answer)."""
    llm = RedactingLLM(cloud, REDACTOR)
    agent = AgentService(llm, FakeSearch(hits), guard=_guard(), reviewed=reviewed)
    question = "I am Ravi Kumar, who signed the leave policy?"
    turn = TurnInput(tenant_id=TENANT, message=question, session_id="s")
    events = agent.run_turn(turn)
    out = []
    while True:
        try:
            step = anext(events)
            out.append(await (asyncio.create_task(_as_task(step)) if own_tasks else step))
        except StopAsyncIteration:
            break
        except _Finished:
            break
    text = "".join(e.text for e in out if isinstance(e, TokenEvent))
    return text, out[-1].answer  # type: ignore[union-attr]


class _Finished(Exception):  # noqa: N818
    pass


async def _as_task(step: Any) -> Any:
    try:
        return await step
    except StopAsyncIteration:  # cannot leave a task
        raise _Finished from None


def answer(text: str) -> str:
    """Names everybody the provider was told about."""
    if "context passages" not in text and "[1] (source" not in text:
        return '{"intent": "knowledge"}'
    people = [n for n in NAMES if n in text]
    people += dict.fromkeys(m[0] for m in IDENTIFIER.finditer(text))
    return f"Signed by {', '.join(people)} [1].\nOUTCOME: answered"


@pytest.mark.parametrize("own_tasks", [False, True])
@sync
async def test_ac_pii_20_only_the_released_name_is_sent_and_shown(own_tasks: bool) -> None:
    cloud = Cloud(answer)
    hits = [make_hit("Asha Rao signed it."), old_hit("Copy for Meena Iyer.", "About Meena Iyer")]
    streamed, stored = await ask(cloud, hits, own_tasks=own_tasks)
    sent = "\n".join(cloud.seen)
    assert "Asha Rao" in sent
    assert "Ravi Kumar" not in sent and "Meena Iyer" not in sent
    for text in (streamed, stored):
        assert "Asha Rao" in text
        assert "Ravi" not in text and "Meena" not in text and "#" not in text
        assert "<PERSON>" in text


@sync
async def test_br_pii_09_a_failing_check_approves_nothing() -> None:
    cloud = Cloud(answer)
    streamed, stored = await ask(cloud, [make_hit("Asha Rao signed it.")], reviewed=down)
    assert "Asha" not in "\n".join(cloud.seen) + streamed + stored


@sync
async def test_br_pii_09_nothing_is_sent_when_detection_fails() -> None:
    class Broken(PresidioTextRedactor):
        async def detect_texts(self, texts: Sequence[str]) -> Any:
            raise RuntimeError("boom")

    cloud = Cloud(lambda t: "x")
    with pytest.raises(LLMUnavailable):
        await RedactingLLM(cloud, Broken(ListedNames())).complete(user("Asha Rao"))
    assert cloud.seen == []


@sync
async def test_the_output_rail_outside_a_turn_masks_everything() -> None:
    ctx = TurnContext(tenant_id=TENANT, user_id=None)
    assert (await _guard().check_output(ctx, "Asha Rao came.")).text == "<PERSON> came."


# --- Reranking ------------------------------------------------------------------------------------


class _Reranker(FakeReranker):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    async def rerank(self, query: str, texts: Sequence[str], top_n: int) -> Any:
        self.sent += [query, *texts]
        return await super().rerank(query, texts, top_n)


@sync
async def test_ac_pii_20_the_rerank_request_follows_the_same_rule() -> None:
    ours, old = index_hit("Asha Rao signed", [1.0, 0.0], 0.9, DOC), index_hit("x", [0.0, 1.0], 0.8)
    old = old.model_copy(
        update={"chunk": old.chunk.model_copy(update={"title": "About Meena Iyer"})}
    )
    for reviewed, kept in ((released, True), (None, False), (down, None)):
        reranker = _Reranker()
        svc = SearchService(
            embedder=FakeEmbedder(dim=2),
            sparse=FakeSparse(),
            index=FakeIndexSearch([ours, old]),
            reranker=reranker,
            redactor=REDACTOR,
            params=SearchParams(prefetch=9, candidates=9, final_k=2, mmr_lambda=0.7),
            reviewed=reviewed,
        )
        question = "Did Asha Rao or Ravi Kumar sign"
        out = await svc.search(TENANT, question, SearchFilters(scope=SCOPE))
        assert len(out.hits) == 2
        if kept is None:  # BR-PII-09: nothing is sent; search answers without reranking
            assert reranker.sent == [] and "rerank" in out.degraded
            continue
        assert ("Asha Rao" in reranker.sent[0]) is kept
        assert not any("Ravi" in t or "Meena" in t for t in reranker.sent)
        await svc.coverage(TENANT, ["Who is Ravi Kumar"], ["x"])
        assert "Ravi" not in "".join(reranker.sent)


def test_br_pii_10_the_table_does_not_show_its_values() -> None:
    ids = Identifiers()
    ids.name("PERSON", "Asha Rao")
    assert "Asha" not in repr(ids) + str(ids.known())
