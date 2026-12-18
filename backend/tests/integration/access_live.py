"""Helpers for live tests that search per-department collections (spec 013). The app seeds its
departments at startup; a test that swaps in its own throwaway `QdrantStore` must create the
same departments' collections in that store, or every search reports them as missing."""

import uuid
from typing import Any

from anyio.from_thread import BlockingPortal
from fastapi.testclient import TestClient

from app.modules.chunking.vectorstore import QdrantStore


def portal(c: TestClient) -> BlockingPortal:
    assert c.portal is not None  # set while the TestClient context is open
    return c.portal


def departments(c: TestClient) -> dict[str, uuid.UUID]:
    """Slug -> id of every department the logged-in caller can see."""
    res = c.get("/departments")
    assert res.status_code == 200, res.text
    return {d["slug"]: uuid.UUID(d["id"]) for d in res.json()}


def provision(c: TestClient, store: QdrantStore) -> dict[str, uuid.UUID]:
    """Create each seeded department's collection in `store`; returns slug -> id."""
    depts = departments(c)
    assert {"hr", "payments", "org-wide", "unassigned"} <= set(depts), depts  # AC-ACC-01
    for dept_id in depts.values():
        portal(c).call(store.ensure_collection, dept_id)
    return depts


async def drop_all(store: QdrantStore) -> None:
    for name in await store._collections():
        await store._c.delete_collection(name)
    await store.close()


def tag_uploads(c: TestClient) -> uuid.UUID:
    """FR-ACC-08 makes departments required on upload: send every `POST /documents` of this
    client to the seeded HR department unless the test names its own. Returns HR's id."""
    hr = departments(c)["hr"]
    real = c.post

    def post(url: Any, **kw: Any) -> Any:
        if url == "/documents":
            kw["data"] = {"departments": str(hr), **(kw.get("data") or {})}
        return real(url, **kw)

    c.post = post  # type: ignore[method-assign]
    return hr
