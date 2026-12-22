"""FR-EVL-01, FR-EVL-02, BR-EVL-01, AC-EVL-01: golden-set parsing, versioned import and seed."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app import main
from app.modules.auth import service as auth_service
from app.modules.auth.models import Role, User
from app.modules.auth.security import create_access_token
from app.modules.evaluation import api, service
from tests.unit.auth_fakes import AllowAllLimiter, FakeRepo, make_user, settings, sync
from tests.unit.evaluation_fakes import FakeEvalRepo
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import ENV

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
ADMIN = make_user("admin@example.com", role=Role.ADMIN)
USER = make_user()


def _line(**kw: object) -> str:
    base: dict[str, object] = {
        "id": "Q1",
        "type": "fact",
        "question": "What is the EDD review period?",
        "answer": "12 months",
        "evidence": [{"doc": "RC-POL-001", "all": ["12 months"], "grade": 3}],
    }
    return json.dumps(base | kw)


def test_ac_evl_01_bundled_seed_parses_59_items() -> None:
    items = service.parse_golden_jsonl(service.DEFAULT_GOLDEN.read_text())
    assert len(items) == 59
    assert sum(i.type == "unanswerable" for i in items) == 6
    assert items[0].evidence[0].all_ == ["TM-014", "INR 20,000", "Block and queue L2"]


@pytest.mark.parametrize(
    ("lines", "needle"),
    [
        (["{not json"], "line 1: invalid JSON"),
        ([_line(), _line()], "line 2: duplicate id Q1"),
        ([_line(type="riddle")], "line 1: type"),
        ([_line(), "", _line(id="Q2", question="")], "line 3: question"),
        ([_line(type="unanswerable")], "line 1: unanswerable item must have no answer"),
        ([_line(answer=None)], "line 1: answerable item needs an answer and evidence"),
        ([""], "no items"),
    ],
)
def test_ac_evl_01_malformed_line_rejected_with_line_number(lines: list[str], needle: str) -> None:
    with pytest.raises(service.GoldenImportError) as exc:
        service.parse_golden_jsonl("\n".join(lines))
    assert needle in str(exc.value)


@sync
async def test_fr_evl_01_each_import_is_a_new_version_and_old_stays() -> None:
    repo = FakeEvalRepo()
    items = service.parse_golden_jsonl(_line())
    v1 = await service.import_golden_set(repo, TENANT, "kyc", items, ADMIN.id)
    two = service.parse_golden_jsonl(_line() + "\n" + _line(id="Q2"))
    v2 = await service.import_golden_set(repo, TENANT, "kyc", two, ADMIN.id)
    assert (v1.version, v1.items, v2.version, v2.items) == (1, 1, 2, 2)
    listed = await service.list_golden_sets(repo, TENANT)
    assert [(s.name, s.version, s.items) for s in listed] == [("kyc", 1, 1), ("kyc", 2, 2)]
    stored = await repo.items(v1.id)
    assert [(i.item_key, i.evidence[0]["all"]) for i in stored] == [("Q1", ["12 months"])]


@sync
async def test_fr_evl_02_seed_imports_once() -> None:
    repo = FakeEvalRepo()
    assert await service.seed_golden(repo, TENANT) is True
    assert await service.seed_golden(repo, TENANT) is False
    (only,) = await service.list_golden_sets(repo, TENANT)
    assert (only.name, only.version, only.items) == ("fintech-risk-golden", 1, 59)


def _auth(user: User) -> dict[str, str]:
    tok = create_access_token(
        user.id, user.tenant_id, user.role.value, settings(), datetime.now(UTC)
    )
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, FakeEvalRepo]]:
    _set_env(monkeypatch, {**ENV, "JWT_SECRET": "s" * 32, "APP_ENV": "test"})
    repo = FakeEvalRepo()
    o = main.app.dependency_overrides
    o[auth_service.get_repo] = lambda: FakeRepo(USER, ADMIN)
    o[auth_service.get_rate_limiter] = AllowAllLimiter
    o[api.get_repo] = lambda: repo
    try:
        with TestClient(main.app) as c:
            yield c, repo
    finally:
        o.clear()


def test_ac_evl_01_import_route_versions_and_rejects_bad_file(
    client: tuple[TestClient, FakeEvalRepo],
) -> None:
    c, _ = client
    files = {"file": ("q.jsonl", (_line() + "\n").encode())}
    one = c.post("/admin/eval/golden-sets", data={"name": "kyc"}, files=files, headers=_auth(ADMIN))
    assert one.status_code == 201, one.text
    two = c.post("/admin/eval/golden-sets", data={"name": "kyc"}, files=files, headers=_auth(ADMIN))
    assert (one.json()["version"], two.json()["version"]) == (1, 2)
    bad = c.post(
        "/admin/eval/golden-sets",
        data={"name": "kyc"},
        files={"file": ("q.jsonl", b'{"id": "Q1"}\n')},
        headers=_auth(ADMIN),
    )
    assert bad.status_code == 422 and "line 1" in bad.json()["detail"]
    listed = c.get("/admin/eval/golden-sets", headers=_auth(ADMIN)).json()
    assert [s["version"] for s in listed if s["name"] == "kyc"] == [1, 2]


def test_evl_security_golden_routes_are_super_admin_only(
    client: tuple[TestClient, FakeEvalRepo],
) -> None:
    c, _ = client
    assert c.get("/admin/eval/golden-sets", headers=_auth(USER)).status_code == 403
    files = {"file": ("q.jsonl", _line().encode())}
    resp = c.post("/admin/eval/golden-sets", data={"name": "x"}, files=files, headers=_auth(USER))
    assert resp.status_code == 403
