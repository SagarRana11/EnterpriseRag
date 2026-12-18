"""FR-ACC-18: access audit events are counted by kind and verdict, and the Grafana "Access"
dashboard is provisioned as code and queries only metrics the access module exports."""

import json
import re
from pathlib import Path

from app.core.metrics import REGISTRY
from app.modules.access import telemetry
from app.modules.access.service import AccessDenied
from tests.unit.access_fakes import TENANT, AccessWorld, user
from tests.unit.auth_fakes import sync

ROOT = Path(__file__).resolve().parents[3]


def _count(kind: str, verdict: str) -> float:
    return REGISTRY.get_sample_value("access_events_total", {"kind": kind, "verdict": verdict}) or 0


@sync
async def test_fr_acc_18_audit_and_denial_are_counted_and_stored() -> None:
    w = AccessWorld(TENANT)
    hr, pay = w.dept("HR"), w.dept("Payments")
    admin, viewer = user("admin"), user()
    w.member(viewer, hr, "viewer")
    searches, denied = _count("cross_department_search", "audit"), _count("access_denied", "deny")
    scopes = REGISTRY.get_sample_value("access_scope_departments_count") or 0

    await w.service.resolve_scope(admin, "all")
    try:
        await w.service.resolve_scope(viewer, [pay])
    except AccessDenied:
        pass

    assert _count("cross_department_search", "audit") == searches + 1
    assert _count("access_denied", "deny") == denied + 1
    assert REGISTRY.get_sample_value("access_scope_departments_count") == scopes + 1
    assert w.audit.kinds() == ["cross_department_search", "access_denied"]
    labels = {
        tuple(sorted(s.labels))
        for m in REGISTRY.collect()
        if m.name.startswith("access_")
        for s in m.samples
    }
    assert labels <= {("kind", "verdict"), (), ("le",)}  # no user, department or document id


def test_fr_acc_18_dashboard_provisioned_and_uses_exported_metrics() -> None:
    dash = json.loads((ROOT / "monitoring/grafana/dashboards/access.json").read_text())
    assert dash["uid"] == "access" and dash["title"] == "Access"
    exprs = " ".join(t["expr"] for p in dash["panels"] for t in p["targets"])
    exported = {telemetry.EVENTS._name, telemetry.SCOPE_DEPARTMENTS._name}
    used = {
        re.sub(r"_(bucket|sum|count|total)$", "", m)
        for m in re.findall(r"\b(access_[a-z_]+)", exprs)
    }
    assert used and used <= {n.removesuffix("_total") for n in exported}
    kinds = set(re.findall(r'kind="([a-z_]+)"', exprs))
    assert kinds == {"cross_department_search", "admin_chat_read"}
