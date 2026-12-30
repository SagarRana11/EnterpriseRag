"""FR-PII-04, FR-PII-05, FR-PII-21, FR-PII-25 to FR-PII-27, BR-PII-08: what admins do."""

import uuid
from collections import Counter

import pytest

from app.modules.privacy.models import AuditRow, ReviewCount
from app.modules.privacy.policy import LOCKED, PLATFORM_RULES
from app.modules.privacy.schemas import (
    Action,
    CategoryPatch,
    Label,
    Level,
    MarkIn,
    PolicyIn,
    general_category_id,
)
from app.modules.privacy.service import (
    EVALUATE_JOB,
    ConflictError,
    Denied,
    InvalidChange,
    NotFoundError,
)
from tests.unit.access_fakes import TENANT
from tests.unit.auth_fakes import sync
from tests.unit.privacy_fakes import HR, PAY, World, text
from tests.unit.test_privacy_reviews import KEEP_PHONE, STAFF, correct, decide, org_policy, rule

A, L = Action, Label


@sync
async def test_ac_pii_02_a_save_makes_a_version_and_the_old_one_stays_readable() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await org_policy(w, rule(A.KEEP))
    await org_policy(w, rule(A.ALIAS))
    old = await w.admin.policy(w.org_admin, Level.ORGANISATION, version=1)
    assert [x.action for x in old.policy.rules] == [A.KEEP]
    versions = await w.admin.policy_versions(w.org_admin, Level.ORGANISATION)
    assert [v.version for v in versions] == [2, 1, 0]
    await w.service.evaluate(r)
    detail = await w.service.detail(w.uploader, r)
    assert detail.policy_versions == {"platform": 0, "organisation": 2, "category": 0}


@sync
async def test_fr_pii_04_two_people_saving_from_the_same_version() -> None:
    w = World()
    await org_policy(w, rule(A.KEEP))
    with pytest.raises(ConflictError):
        await w.admin.save_policy(
            w.org_admin, Level.ORGANISATION, None, PolicyIn(rules=[], base_version=0)
        )


@sync
async def test_ac_pii_01_a_weaker_rule_for_a_locked_type_is_refused() -> None:
    w = World()
    hr = next(c for c in await w.admin.categories(w.org_admin) if c.name == "HR")
    for level, category in ((Level.ORGANISATION, None), (Level.CATEGORY, hr.id)):
        with pytest.raises(InvalidChange):
            await w.admin.save_policy(
                w.org_admin,
                level,
                category,
                PolicyIn(rules=[rule(A.KEEP, None, "IN_PAN")], base_version=0),
            )
    with pytest.raises(InvalidChange):  # only the platform has locks
        await w.admin.save_policy(
            w.org_admin,
            Level.ORGANISATION,
            None,
            PolicyIn(rules=[], locks={"PERSON": A.TAG}, base_version=0),
        )


@sync
async def test_br_pii_08_only_organisation_admins_read_and_change_policies() -> None:
    w = World()
    body = PolicyIn(rules=[], base_version=0)
    for who in (w.uploader, w.hr_admin, w.viewer):
        for call in (
            w.admin.policy(who, Level.ORGANISATION),
            w.admin.policy_versions(who, Level.PLATFORM),
            w.admin.save_policy(who, Level.ORGANISATION, None, body),
            w.admin.save_policy(who, Level.PLATFORM, None, body),
            w.admin.add_category(who, "Legal"),
            w.admin.overview(who),
            w.admin.audit(who, None, 10),
            w.admin.outdated(who),
        ):
            with pytest.raises(Denied):
                await call
    assert len(await w.admin.categories(w.viewer)) == 6  # needed to upload


@sync
async def test_fr_pii_05_categories() -> None:
    w = World()
    names = {c.name for c in await w.admin.categories(w.org_admin)}
    assert names == {"HR", "Customer/KYC", "Contract", "Financial", "Policy/Public", "General"}
    legal = await w.admin.add_category(w.org_admin, "Legal")
    with pytest.raises(ConflictError):
        await w.admin.add_category(w.org_admin, "legal")
    await w.admin.change_category(w.org_admin, legal.id, CategoryPatch(name="Law", enabled=False))
    with pytest.raises(ValueError, match="disabled"):
        await w.service.check_category(TENANT, legal.id)
    general = general_category_id(TENANT)
    with pytest.raises(InvalidChange):
        await w.admin.change_category(w.org_admin, general, CategoryPatch(enabled=False))
    with pytest.raises(InvalidChange):
        await w.admin.save_policy(
            w.org_admin, Level.CATEGORY, general, PolicyIn(rules=[], base_version=0)
        )
    with pytest.raises(NotFoundError):
        await w.admin.change_category(w.org_admin, uuid.uuid4(), CategoryPatch(name="No"))


@sync
async def test_ac_pii_15_a_policy_change_evaluates_exactly_the_affected_waiting_reviews() -> None:
    w = World()
    names, phones = await w.upload(text("Asha Rao left.")), await w.upload(text("+91 98765 43210"))
    await correct(w, names, "Asha Rao", wrong=True)
    await org_policy(w, rule(A.ALIAS))
    assert w.review(names).state == "evaluating" and w.review(phones).state == "uploader_review"
    assert [(j, i) for j, i, _ in w.jobs.sent] == [(EVALUATE_JOB, names)]
    with pytest.raises(ConflictError):  # the old result cannot be approved any more
        await w.service.evaluate(names)
        await w.service.approve(w.uploader, names, 2)
    # FR-PII-21: the correction stayed.
    assert await w.approve(names) == "Asha Rao left."


@sync
async def test_a_type_marked_for_the_first_time_follows_the_policy_of_today() -> None:
    w = World()
    r = await w.upload(text("Zubin left."))
    await org_policy(w, rule(A.ALIAS))
    assert w.review(r).state == "uploader_review"
    await w.service.mark(
        w.uploader, r, MarkIn(revision=1, at="e0", start=0, end=5, entity="PERSON")
    )
    assert await w.approve(r) == "PERSON_1-A7F3 left."
    assert await w.admin.outdated(w.org_admin) == []


@sync
async def test_ac_pii_15_a_rule_without_effect_disturbs_nobody() -> None:
    w = World()
    r = await w.upload(text("Asha Rao left."))
    await org_policy(w, rule(A.TAG))
    assert w.review(r).state == "uploader_review" and w.jobs.sent == []


@sync
async def test_fr_pii_21_an_exception_for_a_type_that_is_locked_now_lapses() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.service.request(w.uploader, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin)
    locks = {**LOCKED, "PHONE_NUMBER": A.PARTIAL}
    rules = [*PLATFORM_RULES]
    await w.admin.save_policy(
        w.org_admin, Level.PLATFORM, None, PolicyIn(rules=rules, locks=locks, base_version=0)
    )
    assert w.review(r).state == "evaluating"
    await w.service.evaluate(r)
    detail = await w.service.detail(w.uploader, r)
    assert [q.state for q in detail.requests] == ["withdrawn"]
    assert "98765" not in await w.approve(r)


@sync
async def test_a_policy_saved_while_a_review_is_evaluated_is_used() -> None:
    w = World()
    r = await w.upload(text("Asha Rao left."))
    await w.service.evaluate_again(w.uploader, r)
    label = w.service._label
    calls = 0

    async def saved_meanwhile(*args: object) -> None:
        nonlocal calls
        calls += 1
        await label(*args)  # type: ignore[arg-type]
        if calls == 1:
            await org_policy(w, rule(A.ALIAS))

    w.service._label = saved_meanwhile  # type: ignore[method-assign, assignment]
    await w.service.evaluate(r)
    assert calls == 2 and w.review(r).policies["organisation"] == 1
    assert await w.approve(r) == "PERSON_1-A7F3 left."


# --- Existing documents (AC-PII-15, AC-PII-16) ----------------------------------------------------


@sync
async def test_ac_pii_15_exactly_the_affected_indexed_documents_are_outdated() -> None:
    w = World()
    names, phones = await w.upload(text("Asha Rao left.")), await w.upload(text("+91 98765 43210"))
    for r in (names, phones):
        await w.approve(r)
    old = await w.upload(text("Ravi Kumar left."))
    await w.approve(old)
    w.versions.unreviewed.add(w.review(old).version_id)
    assert [(d.document_id, d.reason) for d in await w.admin.outdated(w.org_admin)] == [
        (w.review(old).document_id, "never_reviewed")
    ]
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    found = {d.document_id: d for d in await w.admin.outdated(w.org_admin)}
    assert set(found) == {w.review(names).document_id, w.review(old).document_id}
    assert found[w.review(names).document_id].changed_types == ["PERSON"]
    await org_policy(w)  # and back again
    assert len(await w.admin.outdated(w.org_admin)) == 1


@sync
async def test_ac_pii_16_ac_pii_25_a_re_evaluated_document_is_a_new_version_with_its_marks() -> (
    None
):
    w = World()
    r = await w.upload(text("Zubin and Asha Rao, +91 98765 43210"), title="About Asha Rao")
    await w.service.mark(
        w.uploader, r, MarkIn(revision=1, at="e0", start=0, end=5, entity="PERSON")
    )
    await w.service.request(w.uploader, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin)
    await correct(w, r, "+91 98765 43210", label=L.EMPLOYEE)
    # FR-PII-11: the exception made the label count, so an admin confirms it.
    await decide(w, r, w.hr_admin)
    assert "+91 98765 43210" in await w.approve(r)
    before = w.review(r)
    await org_policy(w, rule(A.ALIAS))
    (out,) = await w.admin.re_evaluate(w.org_admin, [before.document_id])
    assert out.result == "started"
    (again,) = await w.admin.re_evaluate(w.org_admin, [before.document_id])
    assert again.result == "already_waiting"
    new = next(x for x in w.all(type(before)) if x.id != before.id)
    await w.service.evaluate(new.id)
    assert w.versions.active_ids[before.document_id] == before.version_id  # still searchable
    detail = await w.service.detail(w.org_admin, new.id)
    assert (detail.version, detail.requests) == (2, [])
    assert [(e.entity, e.action) for e in detail.earlier_exceptions] == [("PHONE_NUMBER", A.KEEP)]
    released = await w.approve(new.id, w.org_admin)
    assert released == "PERSON_2-A7F3 and PERSON_1-A7F3, <PHONE_NUMBER>"
    # From the first copy: the title that search shows was already masked.
    assert w.released(new.id).title == "About PERSON_1-A7F3"
    assert w.versions.parses == 0


@sync
async def test_fr_pii_27_a_document_that_was_never_reviewed_is_parsed_once_more() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.approve(r)
    review = w.review(r)
    w.versions.copies.clear()
    del w.tables.rows["Review", r]
    await w.admin.re_evaluate(w.hr_admin, [review.document_id])
    new = w.all(type(review))[0]
    assert await w.service.evaluate(new.id) == "uploader_review" and w.versions.parses == 1


@sync
async def test_fr_pii_27_only_for_documents_the_admin_manages_and_with_the_switch_on() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.approve(r)
    doc = w.review(r).document_id
    out = await w.admin.re_evaluate(w.pay_admin, [doc, uuid.uuid4()])
    assert {o.result for o in out} == {"not_found"}
    off = World(enabled=False)
    with pytest.raises(ConflictError):
        await off.admin.re_evaluate(off.org_admin, [doc])


# --- Dashboard (AC-PII-18) ------------------------------------------------------------------------


@sync
async def test_ac_pii_18_the_overview_matches_the_reviews() -> None:
    w = World()
    a = await w.upload(text(STAFF, "Ravi Kumar too"))
    b = await w.upload(text("Meena Iyer"), departments=(HR, PAY))
    await w.upload(text("Asha Rao"))
    await correct(w, a, "Ravi Kumar", wrong=True)
    await w.service.mark(
        w.uploader, b, MarkIn(revision=1, at="title", start=0, end=3, entity="PERSON")
    )
    w.later(days=8)
    out = await w.admin.overview(w.org_admin)
    people = next(t for t in out.by_type if t.entity == "PERSON")
    assert (people.count, people.wrong) == (5, 1)  # Asha twice, Meena, "Doc", "doc.pdf"
    assert out.detections == 7 and out.wrong_share == round(1 / 8, 4)
    assert (out.missed_marks, out.waiting, out.overdue, out.outdated) == (2, 3, 3, 0)
    assert out.by_department == {str(HR): 7, str(PAY): 3}
    assert out.by_category == {str(general_category_id(TENANT)): 7}
    stored = Counter({c.entity: 0 for c in w.all(ReviewCount)})
    for c in w.all(ReviewCount):
        stored[c.entity] += c.count
    assert {t.entity: t.count + t.wrong for t in out.by_type} == dict(stored)


@sync
async def test_ac_pii_18_the_audit_log_has_every_action_and_no_value() -> None:
    w = World()
    r = await w.upload(text(STAFF), title="File of Asha Rao")
    await w.service.parts(w.uploader, r, 0, 10)
    await correct(w, r, "Asha Rao", wrong=True)
    await correct(w, r, "ABCDE1234F", wrong=True)
    await decide(w, r, w.hr_admin)
    await w.service.mark(
        w.uploader, r, MarkIn(revision=3, at="e0", start=0, end=8, entity="PERSON")
    )
    await w.service.request(w.uploader, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin, accept=False)
    await w.approve(r)
    gone = await w.upload(text(STAFF))
    await w.service.reject(w.uploader, gone, "Ravi Kumar said no")
    await org_policy(w, rule(A.ALIAS))
    await w.admin.add_category(w.org_admin, "Legal")
    kinds = {a.kind for a in w.all(AuditRow)}
    assert kinds >= {
        "viewed",
        "corrected",
        "correction_requested",
        "marked",
        "requested",
        "decided",
        "approved",
        "released",
        "rejected",
        "policy_saved",
        "category_added",
    }
    seen, cursor = [], None
    while True:
        page = await w.admin.audit(w.org_admin, cursor, 4)
        seen += page.entries
        cursor = page.next_cursor
        if cursor is None:
            break
    assert len(seen) == len(w.all(AuditRow)) == len({e.id for e in seen})
    assert [e.at for e in seen] == sorted((e.at for e in seen), reverse=True)
    for value in ("Asha", "Ravi", "98765", "ABCDE"):
        assert value not in w.stored() and value not in repr(seen)
    only = await w.admin.audit(w.org_admin, None, 50, kinds=["approved"])
    assert [e.kind for e in only.entries] == ["approved"]
    with pytest.raises(InvalidChange):
        await w.admin.audit(w.org_admin, "nonsense", 10)


@sync
async def test_the_policy_view_names_cloud_providers_and_locks() -> None:
    w = World(cloud=("anthropic", "cohere"))
    view = await w.admin.policy(w.org_admin, Level.PLATFORM)
    assert view.cloud_providers == ["anthropic", "cohere"] and view.policy.version == 0
    by_type = {e.entity: e for e in view.entities}
    assert by_type["IN_PAN"].locked == A.PARTIAL and not by_type["PERSON"].partial
