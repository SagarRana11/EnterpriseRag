"""Spec 013 access rules at the `AccessService` seam, over in-memory fakes of its ports.
Covers scope (FR-ACC-05), the role x classification matrix (BR-ACC-01), tag rules (FR-ACC-08),
cache window (FR-ACC-06), lifecycle (FR-ACC-10, FR-ACC-16), memberships (FR-ACC-19), audit
(FR-ACC-18) and the CASL rules (FR-ACC-21)."""

import uuid

import pytest

from app.modules.access.schemas import (
    Classification,
    DepartmentIn,
    DepartmentRole,
    DepartmentStatus,
)
from app.modules.access.service import AccessDenied, ConflictError
from tests.unit.access_fakes import TENANT, AccessWorld, user
from tests.unit.auth_fakes import sync

PUBLIC, INTERNAL, CONFIDENTIAL = (
    Classification.PUBLIC,
    Classification.INTERNAL,
    Classification.CONFIDENTIAL,
)


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("viewer", (PUBLIC, INTERNAL)),
        ("contributor", (PUBLIC, INTERNAL)),
        ("dept_admin", (PUBLIC, INTERNAL, CONFIDENTIAL)),
    ],
)
@sync
async def test_br_acc_01_role_sets_visible_classifications(
    role: str, expected: tuple[Classification, ...]
) -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    who = w.member(user(), hr, role)
    scope = await w.service.resolve_scope(who)
    by_dept = {e.department_id: e.classifications for e in scope.entries}
    # Own department at the role's levels, Org-wide public only, nothing else (AC-ACC-02).
    assert by_dept == {hr: expected, w.org: (PUBLIC,)}
    assert payments not in by_dept and w.unassigned not in by_dept
    assert not scope.cross_department and w.audit.events == []


@sync
async def test_fr_acc_05_no_membership_sees_org_wide_only() -> None:
    w = AccessWorld()
    w.dept("HR")
    scope = await w.service.resolve_scope(user())
    assert scope.department_ids == [w.org]


@sync
async def test_fr_acc_05_requested_departments_narrow_and_keep_org_wide() -> None:
    w = AccessWorld()
    loans, payments = w.dept("Loans"), w.dept("Payments")
    who = w.member(w.member(user(), loans, "viewer"), payments, "viewer")
    scope = await w.service.resolve_scope(who, [payments])
    assert scope.department_ids == [payments, w.org]


@sync
async def test_fr_acc_05_department_outside_access_is_denied_and_recorded() -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    who = w.member(user(), hr, "dept_admin")
    with pytest.raises(AccessDenied):
        await w.service.resolve_scope(who, [payments])
    with pytest.raises(AccessDenied):
        await w.service.resolve_scope(who, "all")
    assert [e["denied"] for e in w.audit.events] == [True, True]


@sync
async def test_d_0194_dept_admin_searches_administered_departments_only() -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    lead = w.member(w.member(user(), hr, "dept_admin"), payments, "viewer")
    scope = await w.service.resolve_search_scope(lead)
    assert {e.department_id: e.classifications for e in scope.entries} == {
        hr: (PUBLIC, INTERNAL, CONFIDENTIAL),
        w.org: (PUBLIC,),
    }
    assert (await w.service.resolve_search_scope(lead, [hr])).department_ids == [hr, w.org]
    for outside in ([payments], [hr, payments], "all"):
        with pytest.raises(AccessDenied):
            await w.service.resolve_search_scope(lead, outside)
    # Chat still covers both.
    assert (await w.service.resolve_scope(lead)).department_ids == [hr, payments, w.org]


@pytest.mark.parametrize("role", ["viewer", "contributor", None])
@sync
async def test_d_0194_other_members_cannot_search(role: str | None) -> None:
    w = AccessWorld()
    hr = w.dept("HR")
    who = w.member(user(), hr, role) if role else user()
    with pytest.raises(AccessDenied):
        await w.service.resolve_search_scope(who)
    assert [e["denied"] for e in w.audit.events] == [True]


@sync
async def test_ac_acc_04_br_acc_04_super_admin_all_or_chosen_is_audited() -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    admin = user("admin")
    everything = await w.service.resolve_scope(admin, "all")
    assert set(everything.department_ids) == {hr, payments, w.org, w.unassigned}
    assert all(e.classifications == (PUBLIC, INTERNAL, CONFIDENTIAL) for e in everything.entries)
    chosen = await w.service.resolve_scope(admin, [hr])
    assert chosen.department_ids == [hr, w.org] and chosen.cross_department
    assert w.audit.kinds() == ["cross_department_search", "cross_department_search"]
    assert [e["reason"] for e in w.audit.events] == ["all", "chosen"]


@sync
async def test_fr_acc_05_super_admin_default_is_own_departments_and_org_wide() -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    admin = w.member(user("admin"), hr, "viewer")
    scope = await w.service.resolve_scope(admin)
    # Not every department and never Unassigned unless asked for (D-0130).
    assert scope.department_ids == [hr, w.org]
    assert payments not in scope.department_ids and w.unassigned not in scope.department_ids
    # BR-ACC-01: a Super Admin reads every classification where they search.
    assert all(e.classifications == (PUBLIC, INTERNAL, CONFIDENTIAL) for e in scope.entries)
    assert not scope.cross_department and w.audit.events == []
    assert (await w.service.resolve_scope(user("admin"))).department_ids == [w.org]


@sync
async def test_fr_acc_05_reach_covers_every_department_for_super_admin_without_audit() -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    admin, viewer = user("admin"), w.member(user(), hr, "viewer")
    assert set((await w.service.reach(admin)).department_ids) == {hr, payments, w.org, w.unassigned}
    assert (await w.service.reach(viewer)).department_ids == [hr, w.org]
    assert await w.service.can_read_document(admin, [payments], "confidential")
    assert not await w.service.can_read_document(viewer, [payments], "public")
    assert w.audit.events == []


@sync
async def test_fr_acc_16_archived_or_provisioning_department_leaves_every_scope() -> None:
    w = AccessWorld()
    hr = w.dept("HR")
    old = w.dept("Old", status="archived")
    new = w.dept("New", status="provisioning")
    who = w.member(w.member(w.member(user(), hr, "viewer"), old, "viewer"), new, "viewer")
    assert (await w.service.resolve_scope(who)).department_ids == [hr, w.org]
    assert set((await w.service.resolve_scope(user("admin"), "all")).department_ids) == {
        hr,
        w.org,
        w.unassigned,
    }


@sync
async def test_ac_acc_06_nfr_acc_03_removed_membership_stops_within_30_seconds() -> None:
    w = AccessWorld()
    hr = w.dept("HR")
    admin, who = user("admin"), w.member(user(), hr, "viewer")
    assert hr in (await w.service.resolve_scope(who)).department_ids
    # Removed behind the service's back (another API replica): the cache may serve it, but
    # never past 30 s.
    w.repo.members_by_id.clear()
    w.clock.now = 29.0
    assert hr in (await w.service.resolve_scope(who)).department_ids
    w.clock.now = 30.0
    assert hr not in (await w.service.resolve_scope(who)).department_ids
    # Removed through the service: effective at once.
    w.member(who, hr, "viewer")
    w.clock.now = 60.0
    assert hr in (await w.service.resolve_scope(who)).department_ids
    await w.service.remove_member(admin, hr, who.id)
    assert hr not in (await w.service.resolve_scope(who)).department_ids


@pytest.mark.parametrize(
    ("role", "classification", "allowed"),
    [
        ("viewer", PUBLIC, False),
        ("contributor", PUBLIC, True),
        ("contributor", INTERNAL, True),
        ("contributor", CONFIDENTIAL, False),
        ("dept_admin", CONFIDENTIAL, True),
    ],
)
@sync
async def test_ac_acc_05_fr_acc_08_tag_rules_by_role(
    role: str, classification: Classification, allowed: bool
) -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    who = w.member(user(), hr, role)
    if allowed:
        await w.service.can_tag(who, [hr], classification)
    else:
        with pytest.raises(AccessDenied):
            await w.service.can_tag(who, [hr], classification)
    # Never another department, whatever the role (403 + event, AC-ACC-05).
    with pytest.raises(AccessDenied):
        await w.service.can_tag(who, [hr, payments], PUBLIC)
    assert w.audit.events[-1]["kind"] == "access_denied"


@sync
async def test_fr_acc_08_system_departments_are_super_admin_only_and_org_wide_public() -> None:
    w = AccessWorld()
    hr = w.dept("HR")
    admin, lead = user("admin"), w.member(user(), hr, "dept_admin")
    await w.service.can_tag(admin, [w.org], PUBLIC)
    await w.service.can_tag(admin, [w.unassigned], CONFIDENTIAL)
    await w.service.can_tag(admin, [hr], CONFIDENTIAL)
    for who, depts, level in (
        (admin, [w.org], INTERNAL),  # BR-ACC-01: Org-wide content is public only
        (lead, [w.org], PUBLIC),
        (lead, [w.unassigned], PUBLIC),  # BR-ACC-02
        (admin, [], PUBLIC),
        (admin, [uuid.uuid4()], PUBLIC),
    ):
        with pytest.raises(AccessDenied):
            await w.service.can_tag(who, depts, level)


@sync
async def test_fr_acc_19_document_read_and_manage() -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    viewer, lead = w.member(user(), hr, "viewer"), w.member(user(), hr, "dept_admin")
    assert await w.service.can_read_document(viewer, [hr], "internal")
    assert not await w.service.can_read_document(viewer, [hr], "confidential")
    assert not await w.service.can_read_document(viewer, [payments], "public")
    # A document in two departments is visible from either (AC-ACC-03).
    assert await w.service.can_read_document(viewer, [payments, hr], "public")
    assert not await w.service.can_manage_document(viewer, [hr])
    assert await w.service.can_manage_document(lead, [hr])
    assert not await w.service.can_manage_document(lead, [hr, payments])
    assert await w.service.can_manage_document(user("admin"), [hr, payments])
    assert w.audit.events == []  # permission probes are not searches


@sync
async def test_ac_acc_01_fr_acc_02_seed_creates_system_and_finance_departments_once() -> None:
    w = AccessWorld()
    w.repo.depts.clear()
    await w.service.seed(TENANT)
    await w.service.seed(TENANT)  # idempotent
    rows = await w.repo.departments(TENANT)
    assert sorted(d.slug for d in rows) == [
        "hr",
        "loans-credit",
        "org-wide",
        "payments",
        "retail-banking",
        "unassigned",
    ]
    assert {d.status for d in rows} == {"active"}
    assert w.provisioner.ready == {d.id for d in rows}


@sync
async def test_fr_acc_10_failed_provisioning_stays_unsearchable_until_the_sweep() -> None:
    w = AccessWorld()
    admin = user("admin")
    w.provisioner.fail = True
    out = await w.service.create_department(admin, DepartmentIn(name="Treasury", slug="treasury"))
    assert out.status == DepartmentStatus.PROVISIONING
    assert out.id not in (await w.service.resolve_scope(admin, "all")).department_ids
    w.provisioner.fail = False
    assert await w.service.provision_pending(TENANT) == 1
    assert out.id in (await w.service.resolve_scope(admin, "all")).department_ids
    with pytest.raises(ConflictError):
        await w.service.create_department(admin, DepartmentIn(name="T2", slug="treasury"))
    with pytest.raises(AccessDenied):
        await w.service.create_department(user(), DepartmentIn(name="X", slug="x"))


@sync
async def test_ac_acc_09_fr_acc_16_purge_needs_archive_then_the_confirmation_token() -> None:
    w = AccessWorld()
    hr = w.dept("HR")
    admin = user("admin")
    w.member(user(), hr, "viewer")
    with pytest.raises(ConflictError):
        await w.service.request_purge(admin, hr)  # not archived yet
    with pytest.raises(ConflictError):
        await w.service.archive_department(admin, w.org)  # system department
    await w.service.archive_department(admin, hr)
    assert hr not in (await w.service.resolve_scope(admin, "all")).department_ids
    with pytest.raises(ConflictError):
        await w.service.confirm_purge(admin, hr, "guess")  # no token requested
    token = (await w.service.request_purge(admin, hr)).confirm_token
    with pytest.raises(ConflictError):
        await w.service.confirm_purge(admin, hr, token + "x")
    assert w.purger.purged == [] and w.provisioner.dropped == []
    await w.service.confirm_purge(admin, hr, token)
    assert w.purger.purged == [hr] and w.provisioner.dropped == [hr]
    assert hr not in w.repo.depts and w.repo.members_by_id == {}
    assert w.audit.kinds()[-1] == "department_purged"
    assert "department_archived" in w.audit.kinds()


@sync
async def test_fr_acc_19_dept_admin_manages_members_of_own_department_only() -> None:
    w = AccessWorld()
    hr, payments = w.dept("HR"), w.dept("Payments")
    admin, lead, new = user("admin"), w.member(user(), hr, "dept_admin"), user()
    await w.service.set_member(lead, hr, new.id, DepartmentRole.VIEWER)
    await w.service.set_member(lead, hr, new.id, DepartmentRole.CONTRIBUTOR)
    assert [(m.user_id, m.role) for m in await w.service.list_members(lead, hr)][-1] == (
        new.id,
        DepartmentRole.CONTRIBUTOR,
    )
    for attempt in (
        w.service.set_member(lead, payments, new.id, DepartmentRole.VIEWER),
        w.service.set_member(lead, hr, new.id, DepartmentRole.DEPT_ADMIN),  # Super Admin only
        w.service.remove_member(new, hr, lead.id),
        w.service.remove_member(lead, hr, lead.id),  # a Dept Admin is removed by Super Admin
        w.service.list_members(new, hr),
    ):
        with pytest.raises(AccessDenied):
            await attempt
    with pytest.raises(ConflictError):
        await w.service.set_member(admin, w.org, new.id, DepartmentRole.VIEWER)
    await w.service.set_member(admin, hr, new.id, DepartmentRole.DEPT_ADMIN)
    await w.service.remove_member(admin, hr, new.id)
    assert w.audit.kinds().count("membership_changed") == 4


@sync
async def test_fr_acc_21_me_lists_departments_and_casl_rules() -> None:
    w = AccessWorld()
    hr = w.dept("HR")
    me = await w.service.me(w.member(user(), hr, "contributor"))
    assert not me.super_admin
    assert {(d.slug, d.role) for d in me.departments} == {
        ("hr", "contributor"),
        ("org-wide", "org_reader"),
    }
    rules = {
        (r.action, r.subject, (r.conditions or {}).get("classification"))
        for r in me.rules
        if (r.conditions or {}).get("department_id") == str(hr)
    }
    assert rules == {
        ("read", "Document", "public"),
        ("read", "Document", "internal"),
        ("tag", "Document", "public"),
        ("tag", "Document", "internal"),
        ("own", "Review", None),  # spec 023
    }
    boss = await w.service.me(user("admin"))
    assert boss.super_admin
    assert [(r.action, r.subject) for r in boss.rules] == [("manage", "all")]
