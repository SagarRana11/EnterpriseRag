"""What the review page needs beside the text: people, the correction behind a detection, and
whether the review step is on (FR-PII-33 to FR-PII-36)."""

from typing import Any

from app.modules.privacy.schemas import CorrectionIn, Label, MarkIn
from app.modules.privacy.service import PrivacyService
from tests.unit.auth_fakes import sync
from tests.unit.privacy_fakes import World, text
from tests.unit.test_privacy_api import call, client, w  # noqa: F401
from tests.unit.test_privacy_reviews import STAFF, correct, decide, groups


@sync
async def test_ac_pii_26_a_review_names_only_its_people() -> None:
    x = World()
    r = await x.upload(text(STAFF))
    await correct(x, r, "ABCDE1234F", wrong=True)
    await decide(x, r, x.hr_admin)
    for who in (x.uploader, x.hr_admin):
        detail = await x.service.detail(who, r)
        assert detail.people == {
            x.uploader.id: x.uploader.email,
            x.hr_admin.id: x.hr_admin.email,
        }
        assert detail.owner_email == x.uploader.email


@sync
async def test_ac_pii_26_a_closed_account_keeps_its_name() -> None:
    x = World()
    r = await x.upload(text(STAFF))
    x.people.users.remove(x.uploader)
    x.people.closed.append(x.uploader)
    (row,) = await x.service.queue(x.hr_admin)
    assert (row.id, row.owner_email) == (r, x.uploader.email)


async def behind(x: World, r: Any) -> dict[str, Any]:
    page = await x.service.parts(x.uploader, r, 0, 100)
    return {d.value: d.correction_id for p in page.parts for d in p.detections}


@sync
async def test_ac_pii_27_a_detection_names_the_correction_that_changed_it() -> None:
    x = World()
    r = await x.upload(text(STAFF))
    assert set((await behind(x, r)).values()) == {None}
    await correct(x, r, "Asha Rao", label=Label.CUSTOMER)
    await correct(x, r, "Asha Rao", wrong=True)
    corrections = (await x.service.detail(x.uploader, r)).corrections
    assert (await behind(x, r))["Asha Rao"] == corrections[-1].id
    assert (await groups(x, r))["Asha Rao"].correction_id == corrections[-1].id
    await x.service.undo(x.uploader, r, corrections[-1].id)
    assert (await behind(x, r))["Asha Rao"] == corrections[0].id
    await x.service.undo(x.uploader, r, corrections[0].id)
    assert (await behind(x, r))["Asha Rao"] is None


@sync
async def test_ac_pii_27_also_a_correction_that_waits_for_an_admin() -> None:
    x = World()
    r = await x.upload(text(STAFF))
    await behind(x, r)  # the result is cached; the revision stays the same
    await correct(x, r, "ABCDE1234F", wrong=True)
    (c,) = (await x.service.detail(x.uploader, r)).corrections
    assert c.pending
    assert (await behind(x, r))["ABCDE1234F"] == c.id
    assert (await groups(x, r))["ABCDE1234F"].correction_id == c.id


@sync
async def test_ac_pii_27_every_place_of_a_mark_names_it() -> None:
    x = World()
    r = await x.upload(text("Project Falcon starts.", "Falcon ends."))
    await x.service.mark(
        x.uploader, r, MarkIn(revision=1, at="e0", start=8, end=14, entity="PERSON")
    )
    (c,) = (await x.service.detail(x.uploader, r)).corrections
    page = await x.service.parts(x.uploader, r, 0, 100)
    assert [d.correction_id for p in page.parts for d in p.detections] == [c.id, c.id]


@sync
async def test_ac_pii_27_a_group_with_different_corrections_names_none() -> None:
    x = World()
    r = await x.upload(text("Employee Asha Rao joined.", "Employee Asha Rao left."))
    page = await x.service.parts(x.uploader, r, 0, 100)
    for d in [d for p in page.parts for d in p.detections if d.value == "Asha Rao"]:
        body = CorrectionIn(revision=x.review(r).revision, detection=d.id, label=Label.CUSTOMER)
        await x.service.correct(x.uploader, r, body)
    group = (await groups(x, r))["Asha Rao"]
    assert group.count == 2 and group.correction_id is None
    assert None not in (await behind(x, r)).values()


@sync
async def test_ac_pii_29_a_review_says_whether_the_caller_opened_it() -> None:
    x = World()
    first, second = await x.upload(text(STAFF)), await x.upload(text(STAFF))
    await x.service.parts(x.uploader, first, 0, 10)
    await x.service.groups(x.hr_admin, second, 0, 10)
    seen = {r.id: r.viewed for r in await x.service.queue(x.uploader)}
    assert seen == {first: True, second: False}
    assert not (await x.service.detail(x.hr_admin, first)).viewed
    assert (await x.service.detail(x.hr_admin, second)).viewed


def test_ac_pii_28_everyone_signed_in_learns_whether_review_is_on(
    client: Any,  # noqa: F811
    w: World,  # noqa: F811
) -> None:
    assert client.get("/privacy/settings").status_code == 401
    out = call(client, w.viewer, "GET", "/settings")
    assert (out.status_code, out.json()) == (200, {"review_enabled": True})
    off: PrivacyService = World(enabled=False).service
    client.app.state.privacy = off
    assert call(client, w.viewer, "GET", "/settings").json() == {"review_enabled": False}
