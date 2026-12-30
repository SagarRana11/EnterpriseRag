"""Spec 023 at the service: evaluation, corrections, marks, requests, approval, release, roles.
Everything runs on in-memory fakes of the ports; the engine and detection rules are real."""

import uuid
from typing import Any

import pytest

from app.core.jobs import RetryLater
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.privacy.models import AuditRow, Review, ReviewRequest
from app.modules.privacy.reviews import ALLOWED, WrongState, move
from app.modules.privacy.schemas import (
    Action,
    BulkItem,
    CorrectionIn,
    DecisionIn,
    Label,
    Level,
    MarkIn,
    PolicyIn,
    RequestIn,
    ReviewState,
    Rule,
)
from app.modules.privacy.service import (
    EVALUATE_JOB,
    MAX_ATTEMPTS,
    RELEASE_JOB,
    ConflictError,
    Denied,
    InvalidChange,
    NotFoundError,
)
from tests.unit.auth_fakes import sync
from tests.unit.privacy_fakes import HR, PAY, World, text
from tests.unit.test_privacy_classify import LabelLLM

S, L, A = ReviewState, Label, Action
STAFF = "Employee Asha Rao joined. Phone +91 98765 43210, PAN ABCDE1234F."


def rule(action: Action, label: Label | None = None, entity: str = "PERSON") -> Rule:
    return Rule(entity=entity, label=label, action=action)


async def org_policy(w: World, *rules: Rule) -> None:
    base = (await w.admin.policy(w.org_admin, Level.ORGANISATION)).policy.version
    await w.admin.save_policy(
        w.org_admin, Level.ORGANISATION, None, PolicyIn(rules=list(rules), base_version=base)
    )


async def groups(w: World, review_id: uuid.UUID, by: CurrentUser | None = None) -> dict[str, Any]:
    page = await w.service.groups(by or w.uploader, review_id, 0, 200)
    return {g.value: g for g in page.groups}


async def correct(
    w: World, review_id: uuid.UUID, value: str, by: CurrentUser | None = None, **kw: Any
) -> int:
    g = (await groups(w, review_id, by))[value]
    body = CorrectionIn(revision=w.review(review_id).revision, group=g.group, **kw)
    return await w.service.correct(by or w.uploader, review_id, body)


async def decide(
    w: World, review_id: uuid.UUID, by: CurrentUser, accept: bool = True, kind: str | None = None
) -> None:
    request = w.open_requests(review_id, kind)[0]
    await w.service.decide(
        by,
        review_id,
        request.id,
        DecisionIn(accept=accept, revision=w.review(review_id).revision),
    )


async def shown(w: World, review_id: uuid.UUID, by: CurrentUser | None = None) -> str:
    page = await w.service.parts(by or w.uploader, review_id, 0, 100)
    return "\n".join(p.sanitized for p in page.parts)


# --- States (FR-PII-13, AC-PII-17) ----------------------------------------------------------------


def test_ac_pii_17_every_state_change_is_allowed_or_refused_as_specified() -> None:
    allowed = {
        ("evaluating", "admin_decision"),
        ("evaluating", "uploader_review"),
        ("uploader_review", "admin_decision"),
        ("admin_decision", "uploader_review"),
        ("uploader_review", "evaluating"),
        ("admin_decision", "evaluating"),
        ("uploader_review", "rejected"),
        ("admin_decision", "rejected"),
        ("uploader_review", "releasing"),
        ("releasing", "released"),
    }
    w = World()
    for a in S:
        for b in S:
            review = Review(state=a.value)
            if (a.value, b.value) in allowed:
                move(review, b, w.now)
                assert review.state == b.value
                assert (review.waiting_since == w.now) is (
                    b in (S.ADMIN_DECISION, S.UPLOADER_REVIEW)
                )
            else:
                with pytest.raises(WrongState):
                    move(review, b, w.now)
                assert review.state == a.value
    assert sum(map(len, ALLOWED.values())) == len(allowed)


# --- The plain journey ----------------------------------------------------------------------------


@sync
async def test_ac_pii_08_the_released_text_is_the_approved_revision() -> None:
    w = World()
    r = await w.upload(text(STAFF), title="File of Asha Rao", filename="Asha Rao.pdf")
    review = w.review(r)
    assert (review.state, review.revision) == ("uploader_review", 1)
    assert w.versions.released == {}
    before = await shown(w, r)
    assert await w.approve(r) == "Employee <PERSON> joined. Phone <PHONE_NUMBER>, PAN <IN_PAN>."
    out = w.released(r)
    assert (out.title, out.filename) == ("File of <PERSON>", "<PERSON>.pdf")
    assert before == "\n".join([out.title, out.filename, out.parsed.text])
    assert out.entities == ["IN_PAN", "PERSON", "PHONE_NUMBER"]
    assert w.review(r).state == "released"


@sync
async def test_br_pii_01_a_document_without_personal_data_still_waits() -> None:
    w = World()
    r = await w.upload(text("Nothing here."))
    assert w.review(r).state == "uploader_review"
    assert (await w.service.groups(w.uploader, r, 0, 50)).total == 0
    assert await w.approve(r) == "Nothing here."


@sync
async def test_ac_pii_08_an_old_revision_gives_409() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await correct(w, r, "Asha Rao", wrong=True)
    with pytest.raises(ConflictError):
        await w.service.approve(w.uploader, r, 1)
    assert (await w.approve(r)).startswith("Employee Asha Rao")


@sync
async def test_ac_pii_08_a_second_approval_gives_409() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.service.approve(w.uploader, r, 1)
    with pytest.raises(WrongState):
        await w.service.approve(w.uploader, r, 1)
    assert [j for j, _, _ in w.jobs.sent] == [RELEASE_JOB]


@sync
async def test_fr_pii_20_reject_deletes_the_copy() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.service.reject(w.uploader, r, "Asha Rao should not be in here")
    review = w.review(r)
    assert (review.state, review.cleared, w.versions.copies) == ("rejected", True, {})
    assert w.versions.versions[review.version_id].status == "rejected"
    with pytest.raises(NotFoundError):
        await w.service.parts(w.hr_admin, r, 0, 10)
    assert "Asha" not in w.stored()


@sync
async def test_reject_waits_until_the_ingest_job_let_go() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    w.versions._set(w.review(r).version_id, status="processing")
    with pytest.raises(ConflictError):
        await w.service.reject(w.uploader, r, None)
    assert w.review(r).state == "uploader_review"


# --- Corrections (AC-PII-09) ----------------------------------------------------------------------


@sync
async def test_ac_pii_09_locked_types_wait_for_an_admin() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    revision = w.review(r).revision
    assert await correct(w, r, "ABCDE1234F", wrong=True) == revision
    assert w.review(r).state == "admin_decision" and "<IN_PAN>" in await shown(w, r)
    with pytest.raises(WrongState):
        await w.service.approve(w.uploader, r, revision)
    with pytest.raises(NotFoundError):  # not an admin of this department
        await decide(w, r, w.pay_admin)
    with pytest.raises(Denied):
        await decide(w, r, w.uploader)
    await decide(w, r, w.hr_admin)
    assert "ABCDE1234F" in await w.approve(r)


@sync
async def test_ac_pii_09_a_denied_correction_changes_nothing() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await correct(w, r, "ABCDE1234F", wrong=True)
    await decide(w, r, w.hr_admin, accept=False)
    assert "<IN_PAN>" in await w.approve(r)


@sync
async def test_ac_pii_09_a_label_that_opens_a_locked_type_waits_and_one_that_does_not_applies() -> (
    None
):
    w = World()
    await org_policy(w, rule(A.PARTIAL, L.EMPLOYEE, "IN_PAN"))
    r = await w.upload(text("Customer with PAN ABCDE1234F here."))
    await correct(w, r, "ABCDE1234F", label=L.EMPLOYEE)
    assert [q.kind for q in w.open_requests(r)] == ["locked_correction"]
    await decide(w, r, w.hr_admin)
    assert "XXXXXX234F" in await shown(w, r)
    await correct(w, r, "ABCDE1234F", label=L.CUSTOMER)  # stricter again: no admin
    assert w.review(r).state == "uploader_review" and "<IN_PAN>" in await shown(w, r)


@sync
async def test_fr_pii_15_one_detection_or_a_whole_column() -> None:
    w = World()
    table = "| Name | N |\n|---|---|\n| Asha Rao | 1 |\n| Ravi Kumar | 2 |"
    doc = ParsedDocument(
        page_count=1,
        elements=[
            ParsedElement(kind="table", text=table, page=1, section=[]),
            ParsedElement(kind="text", text="Asha Rao wrote", page=1, section=[]),
        ],
    )
    r = await w.upload(doc)
    unit = (await groups(w, r))["Ravi Kumar"].unit
    body = CorrectionIn(revision=1, unit=unit, wrong=True)
    await w.service.correct(w.uploader, r, body)
    out = await shown(w, r)
    assert "| Asha Rao | 1 |\n| Ravi Kumar | 2 |" in out and "<PERSON> wrote" in out
    page = await w.service.parts(w.uploader, r, 0, 10)
    last = page.parts[-1].detections[0]
    await w.service.correct(w.uploader, r, CorrectionIn(revision=2, detection=last.id, wrong=True))
    assert "Asha Rao wrote" in await shown(w, r)


@pytest.mark.parametrize(
    "body",
    [
        {"wrong": True},
        {"group": 0, "detection": 0, "wrong": True},
        {"group": 0},
        {"group": 0, "wrong": True, "label": "employee"},
        {"group": 99, "wrong": True},
        {"unit": "e9.c9", "wrong": True},
    ],
)
@sync
async def test_fr_pii_15_an_unclear_correction_is_refused(body: dict[str, Any]) -> None:
    w = World()
    r = await w.upload(text(STAFF))
    with pytest.raises(InvalidChange):
        await w.service.correct(w.uploader, r, CorrectionIn(revision=1, **body))


@sync
async def test_undo_only_by_the_person_who_did_it() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await correct(w, r, "Asha Rao", wrong=True)
    correction = (await w.service.detail(w.uploader, r)).corrections[0]
    with pytest.raises(Denied):
        await w.service.undo(w.hr_admin, r, correction.id)
    await w.service.undo(w.uploader, r, correction.id)
    assert "<PERSON>" in await shown(w, r)
    with pytest.raises(NotFoundError):
        await w.service.undo(w.uploader, r, correction.id)


@sync
async def test_undo_of_a_pending_correction_withdraws_its_request() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await correct(w, r, "ABCDE1234F", wrong=True)
    correction = (await w.service.detail(w.uploader, r)).corrections[0]
    assert correction.pending
    await w.service.undo(w.uploader, r, correction.id)
    assert w.review(r).state == "uploader_review" and w.open_requests(r) == []


# --- Marks (AC-PII-25) ----------------------------------------------------------------------------


@sync
async def test_ac_pii_25_a_mark_is_in_preview_and_release_and_needs_no_admin() -> None:
    w = World()
    r = await w.upload(text("Zubin came.", "Then zubin left."), title="On Zubin")
    body = MarkIn(revision=1, at="e0", start=0, end=6, entity="PERSON")  # with the space after it
    await w.service.mark(w.uploader, r, body)
    assert w.review(r).state == "uploader_review"
    assert await shown(w, r) == "On <PERSON>\ndoc.pdf\n<PERSON> came.\nThen <PERSON> left."
    assert await w.approve(r) == "<PERSON> came.\n\nThen <PERSON> left."
    assert w.released(r).title == "On <PERSON>"
    assert "zubin" not in w.stored().lower()


@sync
async def test_ac_pii_25_removing_the_mark_restores_the_result() -> None:
    w = World()
    r = await w.upload(text("Zubin came."))
    before = await shown(w, r)
    await w.service.mark(
        w.uploader, r, MarkIn(revision=1, at="e0", start=0, end=5, entity="PERSON")
    )
    mark = (await w.service.detail(w.uploader, r)).corrections[0]
    assert mark.kind == "mark" and mark.target == {"at": "e0", "start": 0, "end": 5}
    await w.service.undo(w.uploader, r, mark.id)
    assert await shown(w, r) == before


@pytest.mark.parametrize(
    ("at", "start", "end", "entity"),
    [
        ("e0", 0, 99, "PERSON"),
        ("e0", 5, 5, "PERSON"),
        ("e7", 0, 3, "PERSON"),
        ("e0", 0, 1, "PERSON"),
        ("e0", 2, 9, "PERSON"),  # across a cell border
        ("e0", 2, 6, "SHOE_SIZE"),
    ],
)
@sync
async def test_fr_pii_32_a_bad_selection_is_refused(
    at: str, start: int, end: int, entity: str
) -> None:
    w = World()
    r = await w.upload(text("| Zubin | Mars |\n|---|---|"))
    with pytest.raises(InvalidChange):
        await w.service.mark(
            w.uploader, r, MarkIn(revision=1, at=at, start=start, end=end, entity=entity)
        )


# --- Uncertain detections (FR-PII-11, FR-PII-17, D-0218) ------------------------------------------


async def _uncertain(w: World) -> uuid.UUID:
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    r = await w.upload(text("Asha Rao went home."))
    assert w.review(r).state == "admin_decision" and w.review(r).uncertain == 1
    return r


@sync
async def test_fr_pii_17_an_uncertain_detection_needs_an_admin_also_when_corrected() -> None:
    w = World()
    r = await _uncertain(w)
    await correct(w, r, "Asha Rao", label=L.EMPLOYEE)
    assert "Asha Rao went home." in await shown(w, r)
    with pytest.raises(WrongState):
        await w.service.approve(w.uploader, r, w.review(r).revision)
    await decide(w, r, w.hr_admin)
    assert await w.approve(r) == "Asha Rao went home."


@sync
async def test_fr_pii_17_a_denied_label_goes_back_to_the_strictest_action() -> None:
    w = World()
    r = await _uncertain(w)
    await correct(w, r, "Asha Rao", label=L.EMPLOYEE)
    await decide(w, r, w.hr_admin, accept=False)
    assert await w.approve(r) == "<PERSON> went home."


@sync
async def test_d_0218_a_correction_after_the_admins_answer_needs_the_admin_again() -> None:
    w = World()
    r = await _uncertain(w)
    await decide(w, r, w.hr_admin)
    assert w.review(r).state == "uploader_review"
    await correct(w, r, "Asha Rao", label=L.EMPLOYEE)
    assert w.review(r).state == "admin_decision"
    assert len(w.open_requests(r, "uncertain")) == 1


@sync
async def test_ac_pii_06_a_failing_llm_opens_the_review_with_uncertain_detections() -> None:
    w = World(llm=LabelLLM(fail=True))
    r = await _uncertain(w)
    assert w.review(r).error is None


@sync
async def test_fr_pii_10_a_trusted_llm_label_needs_no_admin() -> None:
    w = World(llm=LabelLLM(), llm_trusted=True)
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    r = await w.upload(text("Asha Rao went home."))
    assert await w.approve(r) == "Asha Rao went home."


# --- Requests and the second person (AC-PII-10, AC-PII-11) ----------------------------------------

KEEP_PHONE = RequestIn(
    kind="exception",
    reason="Asha Rao agreed",
    entity="PHONE_NUMBER",
    label=L.EMPLOYEE,
    action=A.KEEP,
)


@sync
async def test_ac_pii_11_an_exception_changes_only_its_version() -> None:
    w = World()
    r, other = await w.upload(text(STAFF)), await w.upload(text(STAFF))
    await w.service.request(w.uploader, r, KEEP_PHONE)
    assert w.review(r).state == "admin_decision"
    await decide(w, r, w.hr_admin)
    assert "+91 98765 43210" in await w.approve(r)
    assert "98765" not in await w.approve(other)
    assert "Asha" not in w.stored()  # the reason was masked


@pytest.mark.parametrize(
    "change",
    [
        {"entity": "IN_PAN"},
        {"entity": None},
        {"label": None},
        {"action": None},
        {"entity": "PERSON", "action": A.PARTIAL},
        {"entity": "SHOE_SIZE"},
    ],
)
@sync
async def test_ac_pii_11_an_exception_for_a_locked_type_or_without_details_is_refused(
    change: dict[str, Any],
) -> None:
    w = World()
    r = await w.upload(text(STAFF))
    with pytest.raises(InvalidChange):
        await w.service.request(w.uploader, r, KEEP_PHONE.model_copy(update=change))
    assert w.review(r).state == "uploader_review"


@sync
async def test_ac_pii_10_the_requester_cannot_decide_while_someone_else_could() -> None:
    w = World()
    r = await w.upload(text(STAFF), by=w.hr_admin)
    await w.service.request(w.hr_admin, r, KEEP_PHONE)
    with pytest.raises(Denied):
        await decide(w, r, w.hr_admin)
    await decide(w, r, w.org_admin)
    assert not w.all(ReviewRequest)[0].self_decided
    await w.approve(r, w.hr_admin)


@sync
async def test_ac_pii_10_a_sole_admin_can_and_it_is_marked() -> None:
    w = World()
    w.people.users = [w.uploader, w.hr_admin, w.pay_admin]  # the organisation admin is disabled
    r = await w.upload(text(STAFF), by=w.hr_admin)
    await w.service.request(w.hr_admin, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin)
    assert w.all(ReviewRequest)[0].self_decided
    entry = next(a for a in w.all(AuditRow) if a.kind == "decided")
    assert entry.refs["self_decided"] is True


@sync
async def test_br_pii_05_two_departments_need_an_admin_of_both() -> None:
    w = World()
    r = await w.upload(text(STAFF), departments=(HR, PAY))
    await w.service.request(w.uploader, r, KEEP_PHONE)
    for who in (w.hr_admin, w.pay_admin):
        with pytest.raises(NotFoundError):
            await decide(w, r, who)
    w.join(w.hr_admin, PAY, "dept_admin")
    w.access.service._forget(w.org_admin.tenant_id, w.hr_admin.id)
    await decide(w, r, w.hr_admin)


@sync
async def test_fr_pii_15_manual_review_and_withdrawing_it() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    ask = RequestIn(kind="manual_review", reason="please look")
    first = await w.service.request(w.uploader, r, ask)
    with pytest.raises(Denied):
        await w.service.withdraw(w.hr_admin, r, first)
    await w.service.withdraw(w.uploader, r, first)
    assert w.review(r).state == "uploader_review"
    with pytest.raises(ConflictError):
        await w.service.withdraw(w.uploader, r, first)
    await w.service.request(w.uploader, r, ask)
    await decide(w, r, w.hr_admin)
    assert w.review(r).state == "uploader_review"


@sync
async def test_a_decision_on_an_older_revision_or_twice_gives_409() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    q = await w.service.request(w.uploader, r, KEEP_PHONE)
    await correct(w, r, "Asha Rao", wrong=True)
    with pytest.raises(ConflictError):
        await w.service.decide(w.hr_admin, r, q, DecisionIn(accept=True, revision=1))
    now = w.review(r).revision
    await w.service.decide(w.hr_admin, r, q, DecisionIn(accept=True, revision=now))
    with pytest.raises((ConflictError, WrongState)):
        await w.service.decide(w.hr_admin, r, q, DecisionIn(accept=True, revision=now + 1))


# --- Who sees what (AC-PII-19, BR-PII-07) ---------------------------------------------------------


@sync
async def test_ac_pii_19_who_may_see_and_act() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    for who in (w.viewer, w.pay_admin, w.outsider):
        for call in (
            w.service.detail(who, r),
            w.service.parts(who, r, 0, 10),
            w.service.groups(who, r, 0, 10),
            w.service.approve(who, r, 1),
            w.service.reject(who, r, None),
            w.service.request(who, r, KEEP_PHONE),
        ):
            with pytest.raises(NotFoundError):
                await call
        assert await w.service.queue(who) == []
    with pytest.raises(Denied):  # may look, but the uploader approves
        await w.service.approve(w.hr_admin, r, 1)
    await w.approve(r)
    with pytest.raises(Denied):
        await w.service.parts(w.uploader, r, 0, 10)
    assert (await w.service.parts(w.hr_admin, r, 0, 10)).parts
    foreign = w.org_admin.model_copy(update={"tenant_id": uuid.uuid4()})
    with pytest.raises(NotFoundError):
        await w.service.detail(foreign, r)


@sync
async def test_an_uploader_who_lost_the_role_no_longer_sees_the_review() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    w.access.repo.members_by_id.clear()
    w.join(w.hr_admin, HR, "dept_admin")
    w.access.service._forget(w.org_admin.tenant_id)
    with pytest.raises(NotFoundError):
        await w.service.detail(w.uploader, r)
    await w.approve(r, w.hr_admin)  # FR-PII-24: at once, not after seven days


@sync
async def test_br_pii_07_views_are_logged_once_per_sitting() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    for _ in range(3):
        await w.service.parts(w.hr_admin, r, 0, 10)
        await w.service.groups(w.hr_admin, r, 0, 10)
    w.later(minutes=11)
    await w.service.parts(w.hr_admin, r, 5, 10)
    views = [a for a in w.all(AuditRow) if a.kind == "viewed"]
    assert [a.user_id for a in views] == [w.hr_admin.id] * 2


# --- Queue (AC-PII-13, AC-PII-14) -----------------------------------------------------------------


@sync
async def test_ac_pii_14_overdue_reviews_can_be_taken_over() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    w.later(days=6, hours=23)
    with pytest.raises(Denied):
        await w.service.approve(w.hr_admin, r, 1)
    w.later(hours=1)
    (row,) = await w.service.queue(w.hr_admin, overdue=True)
    assert row.overdue and row.can_approve
    await w.approve(r, w.hr_admin)
    assert next(a for a in w.all(AuditRow) if a.kind == "approved").refs["takeover"] is True


@sync
async def test_ac_pii_14_the_seven_days_start_again_when_it_is_somebody_elses_turn() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    w.later(days=6)
    await w.service.request(w.uploader, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin)
    w.later(days=2)
    assert await w.service.queue(w.hr_admin, overdue=True) == []


@sync
async def test_ac_pii_14_a_disabled_uploader_is_replaced_at_once() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    w.people.users.remove(w.uploader)
    await w.approve(r, w.hr_admin)


@sync
async def test_ac_pii_13_bulk_approval_reports_each_one() -> None:
    w = World()
    ok, asked, old, foreign = [await w.upload(text(STAFF)) for _ in range(4)]
    await w.service.request(w.uploader, asked, KEEP_PHONE)
    await correct(w, old, "Asha Rao", wrong=True)
    other = await w.upload(text(STAFF), departments=(PAY,), by=w.pay_admin)
    items = [BulkItem(review_id=i, revision=1) for i in (ok, asked, old, other, uuid.uuid4())]
    out = await w.service.approve_many(w.uploader, items)
    assert [o.result for o in out] == ["approved", "conflict", "conflict", "not_found", "not_found"]
    assert w.review(foreign).state == "uploader_review"
    (denied,) = await w.service.approve_many(w.hr_admin, [BulkItem(review_id=foreign, revision=1)])
    assert denied.result == "forbidden"


# --- Failures and lost work (AC-PII-17, FR-PII-19) ------------------------------------------------


@sync
async def test_ac_pii_17_a_release_that_dies_anywhere_is_finished_later() -> None:
    for step in ("load_copy", "release", "after_release"):
        w = World()
        r = await w.upload(text(STAFF))
        await w.service.approve(w.uploader, r, 1)
        w.service._copies.clear()  # the worker is another process
        w.service._results.clear()
        w.versions.switches[step] = 1
        if step == "load_copy":
            w.versions.switches[step] = 1
        with pytest.raises(RetryLater):
            await w.service.release(r)
        assert w.review(r).state == "releasing"
        assert await w.service.release(r) == "released"
        assert w.released(r).parsed.text.startswith("Employee <PERSON>")
        assert await w.service.release(r) == "skipped"


@sync
async def test_ac_pii_17_the_sweep_finds_lost_jobs() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.service.approve(w.uploader, r, 1)
    w.jobs.sent.clear()
    row = w.tables.rows["Review", r]
    row.updated_at = w.now
    assert (await w.service.sweep())["releasing"] == 0
    w.later(minutes=6)
    assert (await w.service.sweep())["releasing"] == 1
    assert w.jobs.sent == [(RELEASE_JOB, r, 1)]


@sync
async def test_ac_pii_17_an_evaluation_that_fails_is_retried_then_the_version_fails() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.service.evaluate_again(w.uploader, r)
    w.versions.switches["save_copy"] = MAX_ATTEMPTS
    for _ in range(MAX_ATTEMPTS - 1):
        with pytest.raises(RetryLater):
            await w.service.evaluate(r)
    assert await w.service.evaluate(r) == "failed"
    review = w.review(r)
    assert w.versions.versions[review.version_id].status == "failed" and review.error
    # FR-ING-05: the retry runs the pipeline again, which opens the same review.
    v = w.versions.versions[review.version_id].model_copy(update={"status": "processing"})
    w.versions.versions[v.version_id] = v
    await w.service.open(v, text(STAFF))
    assert w.review(r).state == "uploader_review" and w.review(r).error is None


@sync
async def test_ac_pii_17_an_evaluation_that_gave_up_can_be_started_again() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.service.evaluate_again(w.uploader, r)
    w.versions.switches["save_copy"] = MAX_ATTEMPTS
    for _ in range(MAX_ATTEMPTS - 1):
        with pytest.raises(RetryLater):
            await w.service.evaluate(r)
    assert await w.service.evaluate(r) == "failed"
    await w.service.evaluate_again(w.uploader, r)
    assert await w.service.evaluate(r) == "uploader_review"
    assert "<PERSON>" in await w.approve(r)


@sync
async def test_fr_pii_32_the_uploader_sees_the_types_and_their_locks() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    types = {t.entity: t for t in (await w.service.detail(w.uploader, r)).types}
    assert types["PERSON"].locked is None and types["IN_PAN"].locked is not None


@sync
async def test_an_ingest_job_that_runs_twice_does_not_reset_the_review() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await correct(w, r, "Asha Rao", wrong=True)
    v = w.versions.versions[w.review(r).version_id]
    await w.service.open(v, text(STAFF))
    assert w.review(r).revision == 2 and len(w.all(Review)) == 1


@sync
async def test_an_unreadable_copy_is_shown_as_an_error_and_made_again_from_the_original() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    v = w.versions.versions[w.review(r).version_id]
    w.versions.copies[v.document_id, 1] = b"not json"
    w.service._copies.clear()
    w.service._results.clear()
    with pytest.raises(ConflictError):
        await w.service.parts(w.uploader, r, 0, 10)
    await w.service.evaluate_again(w.uploader, r)
    assert w.jobs.sent[-1] == (EVALUATE_JOB, r, 2)
    assert await w.service.evaluate(r) == "uploader_review"
    assert w.versions.parses == 1 and "<PERSON>" in await shown(w, r)


@sync
async def test_a_deleted_document_closes_its_review_and_stops_a_release() -> None:
    w = World()
    r, s = await w.upload(text(STAFF)), await w.upload(text(STAFF))
    await w.service.approve(w.uploader, r, 1)
    for i in (r, s):
        del w.versions.versions[w.review(i).version_id]
    assert await w.service.release(r) == "gone"
    assert (await w.service.sweep())["closed"] == 1
    assert {w.review(i).state for i in (r, s)} == {"rejected"}
    assert w.versions.copies == {} and w.versions.released == {}


@sync
async def test_a_copy_that_could_not_be_deleted_is_deleted_by_the_sweep() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    w.versions.switches["delete_copy"] = 1
    await w.service.reject(w.uploader, r, None)
    assert w.versions.copies and not w.review(r).cleared
    assert (await w.service.sweep())["cleared"] == 1
    assert w.versions.copies == {}


# --- Quarantine (AC-PII-12) -----------------------------------------------------------------------


@sync
async def test_ac_pii_12_nothing_reads_a_quarantined_text_before_its_release() -> None:
    llm = LabelLLM()
    w = World(llm=llm)
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    r = await w.upload(text("Asha Rao went home."))
    v = w.versions.versions[w.review(r).version_id].model_copy(
        update={"version_id": uuid.uuid4(), "document_id": uuid.uuid4(), "status": "quarantined"}
    )
    w.versions.versions[v.version_id] = v
    llm.sent.clear()
    await w.service.hold(v, text("Asha Rao went home."))
    assert (v.document_id, 1) in w.versions.copies and llm.sent == [] and len(w.all(Review)) == 1
    await w.service.resume(v)
    held = w.review_of(v.version_id)
    assert held.state == "evaluating" and w.jobs.sent[-1][0] == EVALUATE_JOB
    with pytest.raises(RetryLater):  # the status change is not committed yet
        await w.service.evaluate(held.id)
    w.versions._set(v.version_id, status="awaiting_review")
    await w.service.evaluate(held.id)
    assert w.review(held.id).state == "admin_decision" and llm.sent
    assert w.versions.parses == 0


@sync
async def test_the_sweep_opens_a_review_that_was_never_made() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    del w.tables.rows["Review", r]
    assert (await w.service.sweep())["opened"] == 1
    assert len(w.all(Review)) == 1


# --- Category -------------------------------------------------------------------------------------


@sync
async def test_fr_pii_15_another_category_evaluates_again() -> None:
    w = World()
    hr = next(c for c in await w.admin.categories(w.uploader) if c.name == "HR")
    policy = PolicyIn(rules=[rule(A.KEEP)], base_version=0)
    await w.admin.save_policy(w.org_admin, Level.CATEGORY, hr.id, policy)
    r = await w.upload(text(STAFF))
    assert "Asha Rao" not in await shown(w, r)
    await w.service.change_category(w.uploader, r, 1, hr.id)
    assert w.review(r).state == "evaluating"
    with pytest.raises(WrongState):
        await w.service.approve(w.uploader, r, w.review(r).revision)
    await w.service.evaluate(r)
    assert "Asha Rao" in await shown(w, r)
    with pytest.raises(InvalidChange):
        await w.service.change_category(w.uploader, r, w.review(r).revision, uuid.uuid4())
