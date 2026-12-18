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
from tests.integration.access_live import departments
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


# --- Spec 013: department scope on chat (AC-ACC-06, AC-ACC-09, AC-ACC-11) ----------------------
def test_ac_acc_11_turn_is_scoped_and_only_super_admin_reads_others_chats(
    client: TestClient,
) -> None:
    c = client
    hit = make_hit("24 days")
    search = FakeSearch([hit])
    _wire(FakeLLM(json_replies=['{"intent":"knowledge"}'], replies=[ANSWER]), search)
    depts = departments(c)
    hit.citation.department_id = depts["hr"]
    user = _user(c, "lead@example.com")
    me = c.get("/auth/me", headers=user).json()["id"]
    put = c.put(f"/departments/{depts['hr']}/members", json={"user_id": me, "role": "dept_admin"})
    assert put.status_code == 200, put.text
    cid = c.post("/conversations", headers=user).json()["id"]
    url = f"/conversations/{cid}/messages"

    # A department the user is not in: refused, nothing searched (BR-ACC-01).
    outside = c.post(
        url, json={"content": "q", "departments": [str(depts["payments"])]}, headers=user
    )
    assert outside.status_code == 403 and search.filters == []

    res = c.post(url, json={"content": "How much leave?"}, headers=user)
    assert res.status_code == 200, res.text
    (filters,) = search.filters
    assert set(filters.scope.department_ids) == {depts["hr"], depts["org-wide"]}  # Q15 default
    mid = _events(res.text)[-1][1]["message_id"]

    # BR-ACC-05: a Dept Admin cannot read other users' chats; the Super Admin can, audited.
    assert c.get("/admin/conversations", headers=user).status_code == 403
    assert c.get(f"/admin/conversations/{cid}/messages", headers=user).status_code == 403
    listed = c.get("/admin/conversations")
    assert listed.status_code == 200 and cid in listed.text
    read = c.get(f"/admin/conversations/{cid}/messages")
    assert read.status_code == 200 and "How much leave?" in read.text
    cites = c.get(f"/admin/conversations/{cid}/messages/{mid}/citations").json()["citations"]
    assert cites[0]["department_id"] == str(depts["hr"]) and cites[0]["text"] == "24 days"

    events = c.get("/admin/security-events", params={"rail": "access"}).json()["items"]
    kinds = {(e["refs"]["kind"], e["verdict"]) for e in events}
    assert {("admin_chat_read", "audit"), ("access_denied", "deny")} <= kinds

    # FR-ACC-05 (D-0130): a Super Admin turn with no departments named stays in own
    # departments plus Org-wide; the whole firm needs "all".
    own = c.post("/conversations").json()["id"]
    _wire(FakeLLM(json_replies=['{"intent":"knowledge"}'], replies=[ANSWER]), search)
    assert c.post(f"/conversations/{own}/messages", json={"content": "Leave?"}).status_code == 200
    assert set(search.filters[-1].scope.department_ids) == {depts["org-wide"]}
    _wire(FakeLLM(json_replies=['{"intent":"knowledge"}'], replies=[ANSWER]), search)
    wide = c.post(
        f"/conversations/{own}/messages", json={"content": "Leave?", "departments": "all"}
    )
    assert wide.status_code == 200
    assert set(search.filters[-1].scope.department_ids) == set(depts.values())

    # AC-ACC-06 / AC-ACC-09: once HR is archived it is in nobody's scope, so the saved
    # citation comes back restricted (no text), and the user's next turn searches Org-wide only.
    archived = c.post(f"/admin/departments/{depts['hr']}/archive")
    assert archived.status_code == 200 and archived.json()["status"] == "archived", archived.text
    cites = c.get(f"/admin/conversations/{cid}/messages/{mid}/citations").json()["citations"]
    assert cites == [{"n": 1, "department_id": str(depts["hr"]), "restricted": True}]
    _wire(FakeLLM(json_replies=['{"intent":"knowledge"}'], replies=[ANSWER]), search)
    again = c.post(url, json={"content": "And sick leave?"}, headers=user)
    assert again.status_code == 200
    assert set(search.filters[-1].scope.department_ids) == {depts["org-wide"]}
