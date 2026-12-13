"""Conversation/sse-api/004 seam: conversation routes through the API against real Postgres
(auth, conversations), with a fake LLM and fake search (FR-AGT-10, FR-AGT-12, BR-AGT-05,
AC-AGT-05, AC-AGT-07, AC-AGT-11, D-0101)."""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from alembic import command
from app import main
from app.core.config import load_settings
from app.modules.agent.service import AgentService
from app.modules.conversation.service import ConversationService
from tests.integration.test_auth_schema_live import CFG
from tests.integration.test_retrieval_api_live import _portal, _reset_login_limit
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM

pytestmark = pytest.mark.integration

EMAIL, PASSWORD = "admin@example.com", "initial-admin-pass"  # test-only
ANSWER = "Staff get 24 days of annual leave [1].\n<<OUTCOME: answered>>"


def _wire(llm: FakeLLM, search: FakeSearch) -> None:
    sessions = async_sessionmaker(main.app.state.db_engine, expire_on_commit=False)
    main.app.state.conversation_service = ConversationService(
        sessions=sessions, agent=AgentService(llm, search), llm=llm, settings=load_settings()
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    try:
        with TestClient(main.app) as c:
            _portal(c).call(_reset_login_limit)
            token = c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
            c.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
            yield c
            _portal(c).call(_reset_login_limit)
    finally:
        command.downgrade(CFG, "base")


def _user(c: TestClient, email: str) -> dict[str, str]:
    created = c.post("/admin/users", json={"email": email, "password": "user-password-1"})
    assert created.status_code == 201, created.text
    tok = c.post("/auth/login", json={"email": email, "password": "user-password-1"}).json()
    h = {"Authorization": f"Bearer {tok['access_token']}"}
    changed = c.post(
        "/auth/password",
        json={"current_password": "user-password-1", "new_password": "user-password-2"},
        headers=h,
    )
    assert changed.status_code in (200, 204), changed.text
    tok = c.post("/auth/login", json={"email": email, "password": "user-password-2"}).json()
    return {"Authorization": f"Bearer {tok['access_token']}"}


def _events(body: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_ac_agt_05_turn_streams_without_citations_and_persists(client: TestClient) -> None:
    c = client
    _wire(
        FakeLLM(json_replies=['{"intent":"knowledge"}'], replies=[ANSWER]),
        FakeSearch([make_hit("24 days")]),
    )
    user = _user(c, "user@example.com")
    conv = c.post("/conversations", headers=user)
    assert conv.status_code == 201
    cid = conv.json()["id"]

    res = c.post(
        f"/conversations/{cid}/messages", json={"content": "How much leave?"}, headers=user
    )
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/event-stream")
    assert "citation" not in res.text and "[1]" not in res.text and "OUTCOME" not in res.text
    events = _events(res.text)
    kinds = [k for k, _ in events]
    assert kinds[:3] == ["step", "step", "step"] and kinds[-1] == "done"
    assert set(kinds) == {"step", "token", "done"}
    text = "".join(d["text"] for k, d in events if k == "token")
    assert text == "Staff get 24 days of annual leave."
    mid = events[-1][1]["message_id"]

    hist = c.get(f"/conversations/{cid}/messages", headers=user)
    assert [(m["role"], m["content"], m["status"]) for m in hist.json()] == [
        ("user", "How much leave?", "complete"),
        ("assistant", "Staff get 24 days of annual leave.", "complete"),
    ]
    assert "citations" not in hist.text

    # AC-AGT-11: citations for Admin only.
    url = f"/admin/conversations/{cid}/messages/{mid}/citations"
    assert c.get(url, headers=user).status_code == 403
    cites = c.get(url)
    assert cites.status_code == 200, cites.text
    body = cites.json()
    assert body["outcome"] == "answered" and body["intent"] == "knowledge"
    assert body["citations"][0]["n"] == 1 and body["citations"][0]["text"] == "24 days"


def test_ac_agt_07_other_users_conversation_is_404(client: TestClient) -> None:
    c = client
    _wire(FakeLLM(json_replies=['{"intent":"small_talk"}'], replies=["hi"]), FakeSearch())
    a, b = _user(c, "a@example.com"), _user(c, "b@example.com")
    cid = c.post("/conversations", headers=a).json()["id"]
    assert c.get(f"/conversations/{cid}/messages", headers=b).status_code == 404
    assert (
        c.post(f"/conversations/{cid}/messages", json={"content": "hi"}, headers=b).status_code
        == 404
    )
    assert (
        c.post(f"/conversations/{cid}/messages", json={"content": ""}, headers=a).status_code == 422
    )
    assert (
        c.post(
            f"/conversations/{cid}/messages", json={"content": "x" * 4001}, headers=a
        ).status_code
        == 422
    )
    assert c.post("/conversations", headers={"Authorization": ""}).status_code == 401


def test_ac_agt_06_llm_down_stream_has_error_and_stored_outcome(client: TestClient) -> None:
    c = client
    _wire(FakeLLM(fail=True), FakeSearch())
    cid = c.post("/conversations").json()["id"]
    res = c.post(f"/conversations/{cid}/messages", json={"content": "q"})
    kinds = [k for k, _ in _events(res.text)]
    assert "error" in kinds and kinds[-1] == "done"
    mid = _events(res.text)[-1][1]["message_id"]
    assert c.get(f"/admin/conversations/{cid}/messages/{mid}/citations").json()["outcome"] == (
        "llm_unavailable"
    )
