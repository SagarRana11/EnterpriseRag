"""Spec 023 over HTTP: status codes, who gets what, and no text in errors or caches."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core import queue
from app.modules.access import service as access_service
from app.modules.auth import service as auth_service
from app.modules.auth.models import Role
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.security import create_access_token
from tests.unit.auth_fakes import AllowAllLimiter, FakeRepo, make_user, settings
from tests.unit.privacy_fakes import World, text
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import ENV
from tests.unit.test_privacy_reviews import STAFF


@pytest.fixture
def w() -> World:
    return World()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, w: World) -> Iterator[TestClient]:
    _set_env(monkeypatch, {**ENV, "JWT_SECRET": "s" * 32, "APP_ENV": "test"})
    users = []
    for u in w.people.users:
        row = make_user(u.email, role=Role(u.role))
        row.id = u.id
        users.append(row)
    o = main.app.dependency_overrides
    o[auth_service.get_repo] = lambda: FakeRepo(*users)
    o[access_service.get_access] = lambda: w.access.service
    o[auth_service.get_rate_limiter] = AllowAllLimiter
    o[queue.get_queue] = lambda: AsyncMock()
    try:
        with TestClient(main.app) as c:
            main.app.state.privacy = w.service
            main.app.state.privacy_admin = w.admin
            yield c
    finally:
        o.clear()


def call(c: TestClient, who: CurrentUser, method: str, path: str, json: Any = None) -> Any:
    token = create_access_token(who.id, who.tenant_id, who.role, settings(), datetime.now(UTC))
    return c.request(
        method, f"/privacy{path}", json=json, headers={"Authorization": f"Bearer {token}"}
    )


def test_the_whole_review_over_http(client: TestClient, w: World) -> None:
    r = asyncio.run(w.upload(text(STAFF)))
    me, admin = w.uploader, w.hr_admin
    (row,) = call(client, me, "GET", "/reviews?mine=true").json()
    assert row["id"] == str(r) and row["can_approve"]
    out = call(client, me, "GET", f"/reviews/{r}/elements")
    assert out.headers["cache-control"] == "no-store" and "Asha Rao" in out.text
    groups = call(client, me, "GET", f"/reviews/{r}/groups?entity=IN_PAN").json()["groups"]
    body = {"revision": 1, "group": groups[0]["group"], "wrong": True}
    assert call(client, me, "POST", f"/reviews/{r}/corrections", body).status_code == 200
    refused = call(client, me, "POST", f"/reviews/{r}/approve", {"revision": 1})
    assert refused.status_code == 409
    request = call(client, admin, "GET", f"/reviews/{r}").json()["requests"][0]
    path = f"/reviews/{r}/requests/{request['id']}/decide"
    rev = w.review(r).revision
    assert call(client, me, "POST", path, {"accept": True, "revision": rev}).status_code == 403
    done = call(client, admin, "POST", path, {"accept": True, "revision": rev})
    assert done.status_code == 200
    ok = call(client, me, "POST", f"/reviews/{r}/approve", done.json())
    assert (ok.status_code, ok.json()) == (202, {"state": "releasing"})


def test_ac_pii_19_other_people_get_404_on_every_review_route(client: TestClient, w: World) -> None:
    r = asyncio.run(w.upload(text(STAFF)))
    some = uuid.uuid4()
    routes: list[tuple[str, str, Any]] = [
        ("GET", "", None),
        ("GET", "/elements", None),
        ("GET", "/groups", None),
        ("POST", "/corrections", {"revision": 1, "group": 0, "wrong": True}),
        ("POST", "/marks", {"revision": 1, "at": "e0", "start": 0, "end": 3, "entity": "PERSON"}),
        ("DELETE", f"/corrections/{some}", None),
        ("PUT", "/category", {"revision": 1, "category_id": str(some)}),
        ("POST", "/evaluate", None),
        ("POST", "/requests", {"kind": "manual_review", "reason": "please look"}),
        ("DELETE", f"/requests/{some}", None),
        ("POST", f"/requests/{some}/decide", {"accept": True, "revision": 1}),
        ("POST", "/approve", {"revision": 1}),
        ("POST", "/reject", {}),
    ]
    for who in (w.viewer, w.pay_admin, w.outsider):
        for method, path, body in routes:
            out = call(client, who, method, f"/reviews/{r}{path}", body)
            assert out.status_code == 404, (method, path, out.text)
            missing = call(client, who, method, f"/reviews/{some}{path}", body)
            assert missing.json() == out.json()  # existence is not visible
    assert w.review(r).state == "uploader_review"


def test_br_pii_08_admin_routes(client: TestClient, w: World) -> None:
    paths = ["/policies/platform", "/policies/organisation/versions", "/overview", "/audit"]
    paths.append("/re-evaluations")
    for path in paths:
        for who in (w.uploader, w.hr_admin, w.viewer):
            assert call(client, who, "GET", path).status_code == 403, path
        assert call(client, w.org_admin, "GET", path).status_code == 200, path
    body = {"rules": [{"entity": "IN_PAN", "action": "keep"}], "base_version": 0}
    bad = call(client, w.org_admin, "PUT", "/policies/organisation", body)
    assert bad.status_code == 422
    body = {"rules": [{"entity": "PERSON", "action": "alias"}], "base_version": 0}
    assert call(client, w.uploader, "PUT", "/policies/organisation", body).status_code == 403
    assert call(client, w.org_admin, "PUT", "/policies/organisation", body).json()["version"] == 1
    assert call(client, w.org_admin, "PUT", "/policies/organisation", body).status_code == 409


def test_every_route_needs_a_login(client: TestClient) -> None:
    routes = [r for r in main.app.openapi()["paths"].items() if r[0].startswith("/privacy")]
    assert len(routes) >= 18
    for path, methods in routes:
        url = path.replace("{level}", "platform")
        for name in ("review_id", "correction_id", "request_id", "category_id"):
            url = url.replace("{" + name + "}", str(uuid.uuid4()))
        for method in methods:
            assert client.request(method.upper(), url, json={}).status_code == 401, (method, path)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/marks", {"revision": 1, "at": "e0", "start": -1, "end": 3, "entity": "PERSON"}),
        ("/approve", {}),
        ("/requests", {"kind": "exception", "reason": "x" * 5000}),
        ("/corrections", {"revision": 1, "group": 0, "label": "alien"}),
    ],
)
def test_bad_bodies_give_422(client: TestClient, w: World, path: str, body: Any) -> None:
    r = asyncio.run(w.upload(text(STAFF)))
    assert call(client, w.uploader, "POST", f"/reviews/{r}{path}", body).status_code == 422


def test_limits_of_pages_and_bulk(client: TestClient, w: World) -> None:
    r = asyncio.run(w.upload(text(STAFF)))
    assert call(client, w.uploader, "GET", f"/reviews/{r}/elements?limit=101").status_code == 422
    items = [{"review_id": str(uuid.uuid4()), "revision": 1}] * 101
    out = call(client, w.uploader, "POST", "/reviews/bulk-approve", {"items": items})
    assert out.status_code == 422
