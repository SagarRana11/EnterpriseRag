"""FR-PII-09 to FR-PII-11, AC-PII-05, AC-PII-06: labels by rules and by the LLM."""

import json
import re
from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import BaseModel

from app.core.ai.llm import ChatMessage, LLMUnavailable
from app.core.guardrails.identifiers import Identifiers, split_open
from app.core.guardrails.pii import Detection, PresidioTextRedactor
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.privacy.classify import by_llm, by_rules, locate
from app.modules.privacy.policy import PolicySet
from app.modules.privacy.result import Found, ReviewCopy, Rules, compute
from app.modules.privacy.schemas import Action, Label, Rule
from tests.unit.auth_fakes import sync
from tests.unit.name_fakes import ListedNames

L = Label
NAMES = ("Asha Rao", "Ravi Kumar", "Meena Iyer", "John Smith")
KEEP_EMPLOYEES = Rules(
    PolicySet(organisation=[Rule(entity="PERSON", label=L.EMPLOYEE, action=Action.KEEP)])
)


class LabelLLM:
    """Records every request; answers from a function of the identifier."""

    model = "fake"

    def __init__(self, answer: Any = None, fail: bool = False) -> None:
        self.answer = answer or (lambda name, n: ("employee", 0.9))
        self.fail = fail
        self.sent: list[str] = []

    async def complete_json(
        self,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        max_tokens: int | None = None,
    ) -> Any:
        self.sent += [m.content for m in messages]
        if self.fail:
            raise LLMUnavailable
        wanted = re.findall(r"<[A-Z_]+#\d+>", messages[-1].content.rpartition("Decide for:")[2])
        items = []
        for n, name in enumerate(wanted):
            label, confidence = self.answer(name, n)
            items.append({"id": name, "label": label, "confidence": confidence, "reason": "r"})
        return schema.model_validate_json(json.dumps({"items": items}))


async def build(*elements: ParsedElement, title: str = "Doc") -> tuple[ReviewCopy, list[Found]]:
    copy = ReviewCopy(
        title=title, filename="d.pdf", parsed=ParsedDocument(page_count=1, elements=list(elements))
    )
    detected = await PresidioTextRedactor(ListedNames(*NAMES)).detect_texts(
        list(copy.texts.values())
    )
    return copy, locate(copy, detected)


def el(text: str, kind: str = "text", section: Sequence[str] = ()) -> ParsedElement:
    return ParsedElement(kind=kind, text=text, page=1, section=list(section))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "section", "category", "label"),
    [
        ("Employee Asha Rao joined.", "", "General", L.EMPLOYEE),
        ("The borrower Asha Rao signed.", "", "General", L.CUSTOMER),
        ("Vendor contact person Asha Rao.", "", "General", L.BUSINESS_CONTACT),
        ("Prime Minister Asha Rao spoke.", "", "General", L.PUBLIC_FIGURE),
        ("Specimen: employee Asha Rao", "", "General", L.SAMPLE_DATA),
        ("Asha Rao joined.", "Staff list", "General", L.EMPLOYEE),
        ("Employee Asha Rao served customer X.", "", "General", L.UNKNOWN),
        ("Asha Rao joined.", "", "General", L.UNKNOWN),
        ("Asha Rao joined.", "", "HR", L.EMPLOYEE),
        ("Asha Rao joined.", "", "Customer/KYC", L.CUSTOMER),
    ],
)
@sync
async def test_fr_pii_09_rules(text: str, section: str, category: str, label: Label) -> None:
    copy, found = await build(el(text, section=[section] if section else []))
    out = by_rules(copy, category, found)
    assert [d.label for d in out if d.at == "e0"] == [label]


@sync
async def test_fr_pii_09_a_category_alone_is_a_weak_hint() -> None:
    copy, found = await build(el("Asha Rao joined."))
    out = by_rules(copy, "HR", found)
    assert 0 < out[0].confidence < 0.7


@sync
async def test_ac_pii_05_a_column_gets_one_label_and_the_table_survives_every_action() -> None:
    rows = "\n".join(f"| {NAMES[n % 4]} | {n} |" for n in range(50))
    text = "| Employee name | Rank |\n|---|---|\n" + rows
    copy, found = await build(el(text, "table"))
    out = by_rules(copy, "General", found)
    assert len(out) == 50 and {(d.label, d.unit) for d in out} == {(L.EMPLOYEE, "e0.c1")}
    copy.detections = out
    for action in (Action.KEEP, Action.ALIAS, Action.TAG):
        policy = PolicySet(organisation=[Rule(entity="PERSON", action=action)])
        shown = compute(copy, Rules(policy), [], "A7F3").text("e0").split("\n")
        assert len(shown) == 52 and all(line.count("|") == 3 for line in shown)


@sync
async def test_ac_pii_06_no_value_is_in_a_request() -> None:
    table = "| Name | Phone |\n|---|---|\n| Asha Rao | +91 98765 43210 |\n| Ravi Kumar | 2 |"
    copy, found = await build(
        el("Meena Iyer heading", "heading", ["Meena Iyer heading"]),
        el("Asha Rao wrote to asha.rao@corp.in and Ravi Kumar.", section=["Meena Iyer heading"]),
        el(table, "table", ["Meena Iyer heading"]),
        title="File of John Smith",
    )
    llm = LabelLLM()
    policy = PolicySet(
        organisation=[
            Rule(entity=e, label=L.EMPLOYEE, action=Action.KEEP)
            for e in ("PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS")
        ]
    )
    out = await by_llm(llm, copy, "General", by_rules(copy, "General", found), Rules(policy), 20)
    sent = "\n".join(llm.sent)
    assert llm.sent and {d.via for d in out} == {"llm"}
    for value in (*NAMES, "98765", "asha.rao", "corp.in"):
        assert value not in sent


@sync
async def test_fr_pii_10_the_llm_is_not_asked_when_the_label_changes_nothing() -> None:
    copy, found = await build(el("Asha Rao joined."))
    llm = LabelLLM()
    await by_llm(llm, copy, "General", by_rules(copy, "General", found), Rules(PolicySet()), 20)
    assert llm.sent == []
    copy, found = await build(el("Employee Asha Rao joined."))
    await by_llm(llm, copy, "General", by_rules(copy, "General", found), KEEP_EMPLOYEES, 20)
    assert llm.sent == []  # the rules were sure


@sync
async def test_ac_pii_06_cap_and_failure_leave_detections_uncertain() -> None:
    copy, found = await build(*(el(f"{n} went home.") for n in NAMES))
    ruled = by_rules(copy, "General", found)
    capped = LabelLLM()
    out = await by_llm(capped, copy, "General", ruled, KEEP_EMPLOYEES, 2)
    assert len(capped.sent) == 2 * 2 and [d.via for d in out] == ["llm", "llm", "none", "none"]
    broken = await by_llm(LabelLLM(fail=True), copy, "General", ruled, KEEP_EMPLOYEES, 20)
    copy.detections = broken
    assert compute(copy, KEEP_EMPLOYEES, [], "A").uncertain == 4


@sync
async def test_fr_pii_10_a_value_is_asked_once_per_document() -> None:
    copy, found = await build(*(el(f"Asha Rao, day {n}.") for n in range(30)))
    llm = LabelLLM()
    out = await by_llm(llm, copy, "General", by_rules(copy, "General", found), KEEP_EMPLOYEES, 20)
    assert len(llm.sent) == 2 and {d.label for d in out} == {L.EMPLOYEE}


@sync
async def test_a_column_with_two_answers_is_unknown() -> None:
    copy, found = await build(
        el("| Name | N |\n|---|---|\n| Asha Rao | 1 |\n| Ravi Kumar | 2 |", "table")
    )
    llm = LabelLLM(lambda name, n: ("employee" if n else "customer", 0.9))
    out = await by_llm(llm, copy, "General", by_rules(copy, "General", found), KEEP_EMPLOYEES, 20)
    assert {d.label for d in out} == {L.UNKNOWN}


@sync
async def test_a_changed_identifier_leaves_the_detection_open() -> None:
    class Wrong(LabelLLM):
        async def complete_json(self, messages: Any, schema: Any, max_tokens: Any = None) -> Any:
            return schema.model_validate(
                {"items": [{"id": "PERSON 1", "label": "employee", "confidence": 1, "reason": ""}]}
            )

    copy, found = await build(el("Asha Rao went home."))
    out = await by_llm(
        Wrong(), copy, "General", by_rules(copy, "General", found), KEEP_EMPLOYEES, 9
    )
    assert out[0].via == "none"


@sync
async def test_a_very_long_paragraph_is_asked_in_parts() -> None:
    text = ("filler words " * 200).join(["", *(f"{n} went. " for n in NAMES)])
    copy, found = await build(el(text))
    llm = LabelLLM()
    out = await by_llm(llm, copy, "General", by_rules(copy, "General", found), KEEP_EMPLOYEES, 20)
    assert {d.via for d in out} == {"llm"}
    assert max(map(len, llm.sent)) < 6000


def test_br_pii_10_identifiers_round_trip() -> None:
    ids = Identifiers()
    text = "Asha met Ravi, then ASHA left"
    out = ids.replace(
        text,
        [
            Detection("PERSON", 0, 4, 1),
            Detection("PERSON", 9, 13, 1),
            Detection("PERSON", 20, 24, 1),
        ],
    )
    assert out == "<PERSON#1> met <PERSON#2>, then <PERSON#1> left"
    assert ids.restore(out) == "Asha met Ravi, then Asha left"
    assert ids.restore("<PERSON#9> and <PERSON>") == "<PERSON> and <PERSON>"


@pytest.mark.parametrize("tail", ["<", "<P", "<PERSON", "<PERSON#", "<PERSON#1"])
def test_split_open_holds_half_an_identifier_back(tail: str) -> None:
    assert split_open("ok " + tail) == ("ok ", tail)
    assert split_open("a < b") == ("a < b", "")
    assert split_open("<PERSON#1>") == ("<PERSON#1>", "")
