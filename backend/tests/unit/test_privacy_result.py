"""FR-PII-14 to FR-PII-16, FR-PII-32, BR-PII-02, BR-PII-03: one revision computed from the review
copy, the policies and what people changed."""

import json
import random
from pathlib import Path

import pytest

from app.core.guardrails.pii import DetectedTexts, Detection, PresidioTextRedactor, mask
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.privacy.classify import locate
from app.modules.privacy.policy import PolicySet
from app.modules.privacy.result import (
    Correction,
    Found,
    Result,
    ReviewCopy,
    Rules,
    compute,
    occurrences,
    ranges,
)
from app.modules.privacy.schemas import Action, Label, Level, Rule
from tests.unit.auth_fakes import sync
from tests.unit.name_fakes import ListedNames

A, L = Action, Label


def el(
    text: str, kind: str = "text", section: list[str] | None = None, page: int = 1
) -> ParsedElement:
    return ParsedElement(kind=kind, text=text, page=page, section=section or [])  # type: ignore[arg-type]


def make(*elements: ParsedElement, title: str = "Doc", names: tuple[str, ...] = ()) -> ReviewCopy:
    """A copy whose detections are the listed names, all PERSON."""
    copy = ReviewCopy(
        title=title,
        filename="doc.pdf",
        parsed=ParsedDocument(page_count=1, elements=list(elements)),
    )
    copy.detections = [
        Found(at=at, entity="PERSON", start=a, end=b, score=1.0)
        for at, text in copy.texts.items()
        for a, b in (ListedNames(*names).find([text])[0] if names else [])
    ]
    return copy


def fix(kind: str, **kw: object) -> Correction:
    return Correction.model_validate(
        {"id": "c", "kind": kind, "user_id": "u", "created_at": "2026-12-29", **kw}
    )


def rules(*org: Rule, exceptions: tuple[Rule, ...] = (), **kw: object) -> Rules:
    return Rules(PolicySet(organisation=org), exceptions=exceptions, **kw)  # type: ignore[arg-type]


def run(copy: ReviewCopy, r: Rules | None = None, *c: Correction) -> Result:
    return compute(copy, r or Rules(PolicySet()), c, "A7F3")


def person(action: Action, label: Label | None = None) -> Rule:
    return Rule(entity="PERSON", label=label, action=action)


@sync
async def test_ac_pii_04_default_policies_give_todays_output_and_keep_the_order() -> None:
    raw = json.loads(
        (Path(__file__).parents[1] / "fixtures/pii/masked_before_split.json").read_text()
    )
    cases = raw["cases"] if isinstance(raw, dict) else raw
    redactor = PresidioTextRedactor(
        ListedNames(*(raw.get("names", []) if isinstance(raw, dict) else []))
    )
    texts = [c["text"] for c in cases]
    copy = make(*(el(t) for t in texts))
    detected = await redactor.detect_texts(list(copy.texts.values()))
    copy.detections = locate(copy, detected)
    shown = run(copy).document()
    by_at = dict(zip(copy.texts, detected.detections, strict=True))
    assert [e.text for e in shown.elements] == [
        mask(t, by_at[f"e{n}"]) for n, t in enumerate(texts)
    ]
    assert sum(map(len, detected.detections)) > 10


def test_ac_pii_09_a_wrong_heading_comes_back_in_the_text_and_in_every_section_path() -> None:
    copy = make(
        el("Kotak Securities", "heading", ["Kotak Securities"]),
        el("Body", section=["Kotak Securities"]),
        names=("Kotak Securities",),
    )
    before = run(copy)
    assert before.document().elements[1].section == ["<PERSON>"]
    assert len(before.items) == 1  # the path is not a second detection
    after = run(copy, None, fix("wrong", ids=[(0, 0)]))
    doc = after.document()
    assert doc.elements[0].text == "Kotak Securities"
    assert doc.elements[1].section == ["Kotak Securities"]
    assert after.items[0].wrong and after.entities == []


def test_section_without_a_heading_element_is_a_place_of_its_own() -> None:
    copy = make(
        el("Body", section=["Ravi Kumar"]),
        el("More", section=["Ravi Kumar"]),
        names=("Ravi Kumar",),
    )
    out = run(copy)
    assert [i.at for i in out.items] == ["s0"]
    assert [e.section for e in out.document().elements] == [["<PERSON>"], ["<PERSON>"]]


def test_ac_pii_09_the_last_correction_counts_and_a_pending_one_does_not() -> None:
    copy = make(el("Ravi Kumar"), names=("Ravi Kumar",))
    r = rules(person(A.KEEP, L.EMPLOYEE), person(A.ALIAS, L.CUSTOMER))
    employee = fix("label", ids=[(0, 0)], label="employee")
    customer = fix("label", ids=[(0, 0)], label="customer")
    assert run(copy, r, customer, employee).text("e0") == "Ravi Kumar"
    assert run(copy, r, employee, customer).text("e0") == "PERSON_1-A7F3"
    waiting = employee.model_copy(update={"pending": True})
    assert run(copy, r, waiting).text("e0") == "<PERSON>"


def test_fr_pii_11_uncertain_is_masked_with_the_strictest_action_until_settled() -> None:
    copy = make(el("Ravi Kumar"), names=("Ravi Kumar",))
    org = (person(A.KEEP, L.EMPLOYEE), person(A.ALIAS, L.CUSTOMER))
    out = run(copy, rules(*org))
    assert out.uncertain == 1 and out.items[0].action == A.TAG
    corrected = fix("label", ids=[(0, 0)], label="employee")
    still = run(copy, rules(*org), corrected)
    # D-0218: shown as corrected, and an admin still has to look at it.
    assert still.uncertain == 1 and still.text("e0") == "Ravi Kumar"
    done = run(copy, rules(*org, settled=True), corrected)
    assert done.uncertain == 0 and done.text("e0") == "Ravi Kumar"
    assert run(copy).uncertain == 0  # default policies treat every label alike


@pytest.mark.parametrize(
    ("label", "confidence", "via", "trusted", "uncertain"),
    [
        ("employee", 0.9, "rule", False, False),
        ("employee", 0.5, "rule", False, True),
        ("unknown", 0.9, "rule", False, True),
        ("employee", 0.9, "llm", False, True),
        ("employee", 0.9, "llm", True, False),
        ("employee", 0.5, "llm", True, True),
        ("employee", 0.9, "none", True, True),
    ],
)
def test_fr_pii_11_when_a_label_counts(
    label: str, confidence: float, via: str, trusted: bool, uncertain: bool
) -> None:
    copy = make(el("Ravi Kumar"), names=("Ravi Kumar",))
    assert copy.detections is not None
    copy.detections[0] = copy.detections[0].model_copy(
        update={"label": L(label), "confidence": confidence, "via": via}
    )
    out = run(copy, rules(person(A.KEEP, L.EMPLOYEE), llm_trusted=trusted))
    assert bool(out.uncertain) is uncertain
    assert (out.text("e0") == "Ravi Kumar") is not uncertain


def test_br_pii_06_an_exception_changes_only_its_label() -> None:
    copy = make(el("Ravi Kumar and Asha Rao"), names=("Ravi Kumar", "Asha Rao"))
    out = run(
        copy,
        rules(exceptions=(person(A.KEEP, L.EMPLOYEE),)),
        fix("label", ids=[(0, 0)], label="employee"),
    )
    assert out.text("e0") == "Ravi Kumar and <PERSON>"
    assert out.items[0].level == Level.EXCEPTION


# --- Marks (FR-PII-32, AC-PII-25) -----------------------------------------------------------------


def mark(at: str, start: int, end: int, entity: str = "PERSON") -> Correction:
    return fix("mark", at=at, start=start, end=end, entity=entity)


def test_ac_pii_25_a_mark_masks_every_equal_occurrence_even_when_the_policy_keeps_the_type() -> (
    None
):
    copy = make(
        el("Asha came. ASHA left. Ashad stays."),
        el("| Name | X |\n|---|---|\n| Asha | 1 |", "table"),
        title="File of Asha",
    )
    for r in (Rules(PolicySet()), rules(person(A.KEEP))):
        out = run(copy, r, mark("e0", 0, 4))
        assert out.text("e0") == "<PERSON> came. <PERSON> left. Ashad stays."
        assert out.text("e1") == "| Name | X |\n|---|---|\n| <PERSON> | 1 |"
        assert out.text("title") == "File of <PERSON>"
        assert out.uncertain == 0
    assert run(copy).text("e0").startswith("Asha came")


def test_ac_pii_25_a_mark_inside_a_kept_longer_name_is_still_masked() -> None:
    copy = make(el("Asha Rao signed"), names=("Asha Rao",))
    assert run(copy, rules(person(A.KEEP)), mark("e0", 0, 4)).text("e0") == "<PERSON> Rao signed"


def test_br_pii_02_a_mark_never_opens_what_was_masked() -> None:
    copy = make(el("Asha Rao signed"), names=("Asha Rao",))
    assert run(copy, None, mark("e0", 0, 4)).text("e0") == "<PERSON> signed"  # inside
    assert run(copy, None, mark("e0", 5, 15)).text("e0") == "<PERSON>"  # across the border
    assert copy.detections is not None
    copy.detections[0] = copy.detections[0].model_copy(update={"entity": "IN_PAN"})
    out = run(copy, None, mark("e0", 5, 15))
    assert "Rao" not in out.text("e0") and out.items[0].entity == "IN_PAN"


def test_ac_pii_25_a_marked_wrong_detection_is_masked_again() -> None:
    copy = make(el("Asha Rao signed"), names=("Asha Rao",))
    out = run(copy, None, fix("wrong", ids=[(0, 0)]), mark("e0", 0, 8))
    assert out.text("e0") == "<PERSON> signed"


def test_ac_pii_25_a_part_of_a_word_can_be_marked() -> None:
    copy = make(el("IDAsha7 and Asha"))
    assert run(copy, None, mark("e0", 2, 6)).text("e0") == "ID<PERSON>7 and <PERSON>"


def test_occurrences_treats_the_value_as_text() -> None:
    assert occurrences("a (b) c", "(b)") == [(2, 5)]
    assert occurrences("Ravi  Kumar\nRavi\nKumar", "ravi kumar") == [(0, 11), (12, 22)]
    assert occurrences("abc", "  ") == []


def test_ranges() -> None:
    assert ranges([3, 1, 2, 7]) == [(1, 3), (7, 7)]
    assert ranges([]) == []


# --- Whole results --------------------------------------------------------------------------------


def test_br_pii_03_same_input_same_text() -> None:
    copy = make(el("Asha Rao met Ravi Kumar"), names=("Asha Rao", "Ravi Kumar"))
    r = rules(person(A.ALIAS))
    one, two = run(copy, r).document(), run(copy, r).document()
    assert one == two and one.elements[0].text == "PERSON_1-A7F3 met PERSON_2-A7F3"


def test_nfr_pii_02_pieces_cover_every_text_once_and_cut_no_replacement() -> None:
    rng = random.Random(7)  # noqa: S311
    names = ("Ravi Kumar", "Asha Rao")
    rows = "\n".join(f"| {rng.choice(names)} | {n} |" for n in range(400))
    prose = "\n".join(f"line {n} {rng.choice(names)}\nRavi\nKumar" for n in range(400))
    copy = make(
        el("| Name | N |\n|---|---|\n" + rows, "table"), el(prose), el("x" * 50_000), names=names
    )
    out = run(copy)
    for at, text in copy.texts.items():
        parts = [(a, b) for where, a, b in out.pieces if where == at]
        assert "".join(text[a:b] for a, b in parts) == text
        for i in out.by_at.get(at, []):
            assert any(a <= i.start and i.end <= b for a, b in parts)
    assert len([p for p in out.pieces if p[0] == "e0"]) > 5


def test_nfr_pii_04_a_correction_and_the_counts_hold_no_value() -> None:
    copy = make(el("Asha Rao met Ravi Kumar"), names=("Asha Rao", "Ravi Kumar"))
    c = mark("e0", 0, 4)
    out = run(copy, None, c)
    assert "Asha" not in c.model_dump_json() and "Asha" not in repr(out.counts())


def test_random_marks_and_corrections_never_leave_a_marked_or_locked_value_readable() -> None:
    """Aggressive: 400 random documents. Whatever people do, marked text and undecided locked
    values stay hidden, and items never overlap."""
    rng = random.Random(23)  # noqa: S311
    words = ["alpha", "Beta", "Gamma", "delta", "Omega", "Sigma"]
    for _ in range(400):
        text = " ".join(rng.choice(words) for _ in range(12))
        copy = make(el(text))
        starts = [m for m in range(len(text)) if m == 0 or text[m - 1] == " "]
        found, at = [], 0
        for s in starts:
            if s < at or rng.random() < 0.6:
                continue
            e = text.find(" ", min(len(text) - 1, s + rng.randint(1, 12)))
            at = len(text) if e == -1 else e
            found.append(
                Found(at="e0", entity=rng.choice(["PERSON", "IN_PAN"]), start=s, end=at, score=1)
            )
        copy.detections = found
        s = rng.choice(starts)
        e = text.find(" ", s + 3)
        m = mark("e0", s, len(text) if e == -1 else e)
        fixes = [
            fix("wrong", ids=[(n, n)])
            for n, d in enumerate(found)
            if d.entity == "PERSON" and rng.random() < 0.4
        ]
        out = run(copy, rules(person(rng.choice(list(A)[:1] + [A.TAG, A.ALIAS]))), *fixes, m)
        items = out.by_at.get("e0", [])
        assert all(a.end <= b.start for a, b in zip(items, items[1:], strict=False))
        shown = out.text("e0")
        assert not occurrences(shown, text[m.start : m.end]), (text, shown)
        for d in found:
            if d.entity == "IN_PAN":
                assert any(i.start <= d.start and d.end <= i.end and i.masked for i in items)


def test_detected_texts_of_a_table_get_their_column() -> None:
    text = "Staff\n| Name | Phone |\n|---|---|\n| Asha Rao | 1 |\n| Ravi Kumar | 2 |\nend Asha Rao"
    copy = make(el(text, "table"), names=("Asha Rao", "Ravi Kumar"))
    raw = [
        [
            Detection("PERSON", a, b, 1.0)
            for a, b in ListedNames("Asha Rao", "Ravi Kumar").find([t])[0]
        ]
        for t in copy.texts.values()
    ]
    found = locate(copy, DetectedTexts(raw, ["PERSON"]))
    assert [f.unit for f in found] == ["e0.c1", "e0.c1", None]
