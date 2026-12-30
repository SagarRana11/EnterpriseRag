"""Spec 023: a lock, a decision or a crash that comes between a person's change and the release."""

import uuid
from collections.abc import Sequence
from typing import Any

import pytest

from app.core.guardrails.kept import KeptValues, use
from app.core.guardrails.pii import PresidioTextRedactor
from app.modules.auth.schemas import CurrentUser
from app.modules.privacy.models import AuditRow, Review, ReviewRequest
from app.modules.privacy.policy import LOCKED, PLATFORM_RULES
from app.modules.privacy.schemas import Action, CorrectionIn, Label, Level, MarkIn, PolicyIn
from app.modules.privacy.service import Denied, Options
from app.modules.retrieval.embedding import RedactingEmbedder, query_embedder
from tests.unit.access_fakes import TENANT, user
from tests.unit.auth_fakes import sync
from tests.unit.name_fakes import ListedNames
from tests.unit.privacy_fakes import HR, NAMES, World, text
from tests.unit.test_privacy_reviews import (
    KEEP_PHONE,
    STAFF,
    correct,
    decide,
    groups,
    org_policy,
    rule,
    shown,
)

A, L = Action, Label
PHONE = "+91 98765 43210"


async def lock_phone(w: World, action: Action = A.TAG) -> None:
    body = PolicyIn(
        rules=[*PLATFORM_RULES], locks={**LOCKED, "PHONE_NUMBER": action}, base_version=0
    )
    await w.admin.save_policy(w.org_admin, Level.PLATFORM, None, body)


async def again(w: World, r: uuid.UUID) -> None:
    assert w.review(r).state == "evaluating"
    await w.service.evaluate(r)


@pytest.mark.parametrize("action", [A.PARTIAL, A.TAG])
@sync
async def test_br_pii_06_a_lock_alone_ends_an_accepted_exception(action: Action) -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await w.service.request(w.uploader, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin)
    await lock_phone(w, action)
    await again(w, r)
    assert "98765" not in await w.approve(r)
    assert "exception_lapsed" in {a.kind for a in w.all(AuditRow)}


@sync
async def test_br_pii_02_a_correction_after_the_lock_needs_an_admin() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await lock_phone(w)
    await again(w, r)
    await correct(w, r, PHONE, wrong=True)
    assert w.review(r).state == "admin_decision"
    assert PHONE not in await shown(w, r)


@pytest.mark.parametrize("accept", [True, False])
@sync
async def test_br_pii_02_a_correction_made_before_the_lock_waits_for_an_admin(accept: bool) -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await correct(w, r, PHONE, wrong=True)
    await lock_phone(w)
    await again(w, r)
    (request,) = w.open_requests(r, "locked_correction")
    assert request.requested_by == w.uploader.id and w.review(r).state == "admin_decision"
    assert PHONE not in await shown(w, r)
    await decide(w, r, w.hr_admin, accept)
    # What an admin accepted is not asked again.
    await w.service.evaluate_again(w.uploader, r)
    await w.service.evaluate(r)
    assert w.open_requests(r) == []
    assert (PHONE in await w.approve(r)) is accept


@sync
async def test_br_pii_02_an_older_correction_does_not_come_back_through_undo() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    await correct(w, r, PHONE, wrong=True)
    await correct(w, r, PHONE, label=L.CUSTOMER)
    last = w.review(r).corrections[-1]["id"]
    await lock_phone(w)
    await again(w, r)
    await w.service.undo(w.uploader, r, uuid.UUID(last))
    assert PHONE not in await shown(w, r)


@sync
async def test_fr_pii_26_a_released_exception_is_outdated_once_its_type_is_locked() -> None:
    w = World()
    r, plain = await w.upload(text(STAFF)), await w.upload(text(STAFF))
    await w.service.request(w.uploader, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin)
    assert PHONE in await w.approve(r)
    await w.approve(plain)
    await lock_phone(w)
    outdated = await w.admin.outdated(w.org_admin)
    assert [d.document_id for d in outdated] == [w.review(r).document_id]


@sync
async def test_fr_pii_11_an_exception_does_not_cover_an_unclear_label() -> None:
    w = World()
    hr = next(c for c in await w.admin.categories(w.org_admin) if c.name == "HR")
    r = await w.upload(text(f"Call {PHONE} about the loan."), category_id=hr.id)
    await w.service.request(w.uploader, r, KEEP_PHONE)
    await decide(w, r, w.hr_admin)
    assert (await groups(w, r))[PHONE].uncertain and w.review(r).state == "admin_decision"
    await decide(w, r, w.hr_admin)
    assert PHONE not in await w.approve(r)


async def _by_dept_admin(w: World) -> uuid.UUID:
    """Their label changes nothing until they move the document to another category."""
    cats = {c.name: c.id for c in await w.admin.categories(w.org_admin)}
    body = PolicyIn(rules=[rule(A.KEEP, L.EMPLOYEE)], base_version=0)
    await w.admin.save_policy(w.org_admin, Level.CATEGORY, cats["HR"], body)
    r = await w.upload(text("Asha Rao asked."), by=w.hr_admin, category_id=cats["Contract"])
    await correct(w, r, "Asha Rao", by=w.hr_admin, label=L.EMPLOYEE)
    await w.service.change_category(w.hr_admin, r, w.review(r).revision, cats["HR"])
    await w.service.evaluate(r)
    return r


@sync
async def test_br_pii_04_an_uploading_admin_cannot_accept_an_own_earlier_label() -> None:
    w = World()
    r = await _by_dept_admin(w)
    with pytest.raises(Denied):
        await decide(w, r, w.hr_admin)
    await decide(w, r, w.org_admin)
    assert "Asha Rao" in await w.approve(r, w.hr_admin)


@sync
async def test_br_pii_04_alone_it_is_marked() -> None:
    w = World()
    r = await _by_dept_admin(w)
    w.people.users = [w.hr_admin]
    await decide(w, r, w.hr_admin)
    assert [q.self_decided for q in w.all(ReviewRequest)] == [True]


# --- Crashes and deleted documents ----------------------------------------------------------------


@sync
async def test_ac_pii_25_marks_survive_a_crash_before_the_new_review_exists() -> None:
    w = World()
    r = await w.upload(text("Zubin signed."))
    mark = MarkIn(revision=1, at="e0", start=0, end=5, entity="PERSON")
    await w.service.mark(w.uploader, r, mark)
    assert await w.approve(r) == "<PERSON> signed."
    await w.versions.new_version(TENANT, w.review(r).document_id, w.org_admin.id)
    w.later(hours=1)
    assert (await w.service.sweep())["opened"] == 1
    new = next(x for x in w.all(Review) if x.id != r)
    await w.service.evaluate(new.id)
    assert await w.approve(new.id, w.org_admin) == "<PERSON> signed."


@sync
async def test_br_pii_07_the_sweep_deletes_released_copies_of_deleted_documents() -> None:
    w = World()
    kept, gone = [await w.upload(text(STAFF)) for _ in range(2)]
    await w.approve(kept)
    await w.approve(gone)
    del w.versions.versions[w.review(gone).version_id]
    assert (await w.service.sweep())["closed"] == 1
    assert list(w.versions.copies) == [(w.review(kept).document_id, 1)]
    assert w.review(gone).cleared and w.review(gone).state == "released"
    assert (await w.service.sweep())["closed"] == 0


@sync
async def test_ac_pii_17_a_rejection_that_died_half_way_is_finished_not_retried() -> None:
    w = World()
    r = await w.upload(text(STAFF))
    w.versions._set(w.review(r).version_id, status="rejected")
    await w.service.approve(w.uploader, r, 1)
    assert await w.service.release(r) == "gone"
    assert w.review(r).state == "rejected" and w.versions.copies == {}


# --- Providers ------------------------------------------------------------------------------------


class Asked:
    def __init__(self) -> None:
        self.seen: list[str] = []

    async def complete_json(self, messages: Sequence[Any], schema: Any, max_tokens: Any = 0) -> Any:
        self.seen.append(messages[-1].content)
        return schema(items=[])


@sync
async def test_ac_pii_06_a_value_detection_missed_elsewhere_is_hidden_too() -> None:
    w = World(llm=(llm := Asked()))
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    await w.upload(
        text("Asha Rao wrote it. Signed: ASHA  RAO."),
        title="From ASHA RAO",
    )
    assert llm.seen and "asha" not in " ".join(llm.seen).lower()


class Vectors:
    def __init__(self) -> None:
        self.seen: list[str] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.seen += texts
        return [[0.0] for _ in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.seen.append(text)
        return [0.0]


@sync
async def test_fr_pii_29_a_cloud_embedder_gets_only_approved_values() -> None:
    inner = Vectors()
    embedder = RedactingEmbedder(inner, PresidioTextRedactor(ListedNames(*NAMES)))
    kept = KeptValues()
    kept.approve(["Asha Rao owns the policy."])
    await embedder.embed_query("Asha Rao and Ravi Kumar?")
    with use(kept):
        await embedder.embed_query("Asha Rao and Ravi Kumar?")
        await embedder.embed(["Ravi Kumar"])
    assert inner.seen == ["<PERSON> and <PERSON>?", "Asha Rao and <PERSON>?", "<PERSON>"]


def test_fr_pii_29_the_policy_view_names_a_cloud_embedder() -> None:
    from app.core.config import Settings

    settings = Settings.model_construct(
        **{
            **{n: f.default for n, f in Settings.model_fields.items()},
            "llm_provider": "local",
            "cohere_api_key": None,
            "embed_provider": "openai",
        }
    )
    assert Options.of(settings).cloud == ("openai",)


@sync
async def test_br_pii_04_a_second_dept_admin_may_decide() -> None:
    w = World()
    other: CurrentUser = user()
    w.join(other, HR, "dept_admin")
    w.people.users.append(other)
    r = await _by_dept_admin(w)
    await decide(w, r, other)
    assert "Asha Rao" in await w.approve(r, w.hr_admin)


@sync
async def test_br_pii_04_who_takes_over_cannot_accept_and_approve_an_own_label() -> None:
    w = World()
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    r = await w.upload(text("Asha Rao asked."))
    w.people.users.remove(w.uploader)
    await correct(w, r, "Asha Rao", by=w.hr_admin, label=L.EMPLOYEE)
    with pytest.raises(Denied):
        await decide(w, r, w.hr_admin)
    await decide(w, r, w.org_admin)
    assert "Asha Rao" in await w.approve(r, w.hr_admin)


@sync
async def test_br_pii_04_nor_when_the_review_is_overdue_only_later() -> None:
    w = World()
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    r = await w.upload(text("Asha Rao asked."))
    await correct(w, r, "Asha Rao", by=w.hr_admin, label=L.EMPLOYEE)
    await decide(w, r, w.hr_admin)  # the uploader still has to approve
    w.later(days=8)
    with pytest.raises(Denied, match="labelled and accepted"):
        await w.approve(r, w.hr_admin)
    assert "Asha Rao" in await w.approve(r, w.org_admin)


@pytest.mark.parametrize("locked", [("PHONE_NUMBER",), ("PERSON", "PHONE_NUMBER")])
@sync
async def test_br_pii_02_accepting_an_uncertain_name_says_nothing_about_a_later_lock(
    locked: tuple[str, ...],
) -> None:
    """One correction covers an uncertain name and a certain phone number of a column."""
    w = World()
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    r = await w.upload(text(f"| Contact |\n|---|\n| Asha Rao {PHONE} |"))
    unit = (await groups(w, r))[PHONE].unit
    assert unit is not None
    body = CorrectionIn(revision=w.review(r).revision, unit=unit, wrong=True)
    await w.service.correct(w.uploader, r, body)
    await decide(w, r, w.hr_admin, kind="uncertain")
    locks = {**LOCKED, **dict.fromkeys(locked, A.TAG)}
    save = PolicyIn(rules=[*PLATFORM_RULES], locks=locks, base_version=0)
    await w.admin.save_policy(w.org_admin, Level.PLATFORM, None, save)
    await again(w, r)
    assert w.open_requests(r, "locked_correction") and PHONE not in await shown(w, r)
    for request in w.open_requests(r):
        await decide(w, r, w.hr_admin, False, request.kind)
    assert PHONE not in await w.approve(r)


@pytest.mark.parametrize("before", range(1480, 1512, 2))
@sync
async def test_ac_pii_06_a_missed_value_is_not_cut_at_the_end_of_the_text(before: int) -> None:
    w = World(llm=(llm := Asked()))
    await org_policy(w, rule(A.KEEP, L.EMPLOYEE))
    filler = "x " * ((before - len("Asha Rao wrote. ")) // 2)
    await w.upload(text(f"Asha Rao wrote. {filler}ASHA            RAO ended it."))
    sent = " ".join(llm.seen).lower()
    assert sent and "asha" not in sent and " rao" not in sent


@pytest.mark.parametrize(("provider", "masked"), [("openai", True), ("local", False)])
def test_fr_pii_29_search_masks_only_for_a_cloud_embedder(provider: str, masked: bool) -> None:
    from app.core.config import Settings

    settings = Settings.model_construct(
        **{
            **{n: f.default for n, f in Settings.model_fields.items()},
            "embed_provider": provider,
            "openai_api_key": None,
        }
    )
    embedder = query_embedder(settings, PresidioTextRedactor(ListedNames(*NAMES)))
    assert isinstance(embedder, RedactingEmbedder) is masked
