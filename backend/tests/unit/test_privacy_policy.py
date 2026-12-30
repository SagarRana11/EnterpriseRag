"""AC-PII-01, AC-PII-03, BR-PII-02: the policy engine and what each action does to a value."""

import itertools

import pytest

from app.core.guardrails.pii import PresidioTextRedactor
from app.modules.privacy.policy import (
    ENTITIES,
    LOCKED,
    PLATFORM_RULES,
    InvalidPolicy,
    PolicySet,
    changed_types,
    check_rules,
)
from app.modules.privacy.schemas import Action, Label, Level, Rule
from app.modules.privacy.transform import Aliases, Edit, apply, merge, partial, replacement
from tests.unit.name_fakes import ListedNames

A, L = Action, Label


def _r(action: Action | None, label: Label | None, entity: str = "PERSON") -> list[Rule]:
    return [] if action is None else [Rule(entity=entity, label=label, action=action)]


def test_ac_pii_01_every_combination_of_level_label_and_lock() -> None:
    """The expected answer is worked out here in the words of FR-PII-02, not by the engine."""
    options: list[Action | None] = [None, *Action]
    cases = 0
    for cat_label, cat_any, org_label, org_any, lock in itertools.product(options, repeat=5):
        policy = PolicySet(
            platform=_r(A.ALIAS, None),
            locks={} if lock is None else {"PERSON": lock},
            organisation=_r(org_any, None) + _r(org_label, L.EMPLOYEE),
            category=_r(cat_any, None) + _r(cat_label, L.EMPLOYEE),
        )
        for label in (L.EMPLOYEE, L.CUSTOMER):
            order = [cat_any, org_any, A.ALIAS]
            if label == L.EMPLOYEE:
                order = [cat_label, cat_any, org_label, org_any, A.ALIAS]
            wanted = next(a for a in order if a is not None)
            if lock is not None and list(A).index(wanted) < list(A).index(lock):
                wanted = lock
            assert policy.decide("PERSON", label).action == wanted
            cases += 1
    assert cases == 2 * 5**5


def test_fr_pii_02_the_level_that_decided_is_named() -> None:
    policy = PolicySet(category=_r(A.KEEP, L.EMPLOYEE), organisation=_r(A.ALIAS, None))
    assert policy.decide("PERSON", L.EMPLOYEE).level == Level.CATEGORY
    assert policy.decide("PERSON", L.CUSTOMER).level == Level.ORGANISATION
    assert policy.decide("PHONE_NUMBER", L.CUSTOMER).level == Level.PLATFORM
    locked = PolicySet(category=_r(A.KEEP, None, "IN_PAN"))
    assert locked.decide("IN_PAN", L.UNKNOWN).level == Level.PLATFORM


def test_br_pii_06_an_exception_covers_one_type_and_label_and_never_opens_a_lock() -> None:
    exceptions = [
        Rule(entity="PERSON", label=L.EMPLOYEE, action=A.KEEP),
        Rule(entity="IN_PAN", label=L.EMPLOYEE, action=A.KEEP),
    ]
    policy = PolicySet()
    kept = policy.excepted("PERSON", L.EMPLOYEE, exceptions)
    assert kept is not None and kept.action == A.KEEP
    assert policy.excepted("PERSON", L.CUSTOMER, exceptions) is None
    capped = policy.excepted("IN_PAN", L.EMPLOYEE, exceptions)
    assert capped is not None and capped.action == A.PARTIAL


def test_fr_pii_03_the_platform_starts_with_tags_and_locks() -> None:
    policy = PolicySet()
    assert {policy.decide(e, x).action for e in ENTITIES for x in L} == {A.TAG}
    assert set(LOCKED.values()) == {A.PARTIAL}
    for entity in ("IN_AADHAAR", "IN_PAN", "CREDIT_CARD", "IBAN_CODE", "IN_UPI_ID"):
        assert entity in LOCKED
    assert policy.decide("SOMETHING_NEW", L.UNKNOWN).action == A.TAG
    check_rules(PLATFORM_RULES, LOCKED, platform=True)


def test_fr_pii_03_every_type_the_detector_reports_has_a_rule() -> None:
    redactor = PresidioTextRedactor(ListedNames())
    redactor._get()
    # These three need spaCy's own name model, which is not installed (D-0209).
    assert set(redactor._entities) - {"AGE", "EMAIL", "ID"} == set(ENTITIES) - {"PERSON"}


@pytest.mark.parametrize(
    "rules",
    [
        _r(A.TAG, None, "SHOE_SIZE"),
        _r(A.KEEP, None, "IN_PAN"),
        _r(A.KEEP, L.SAMPLE_DATA, "CREDIT_CARD"),
        _r(A.PARTIAL, None, "PERSON"),
        _r(A.KEEP, None) + _r(A.TAG, None),
    ],
)
def test_ac_pii_01_fr_pii_04_a_bad_policy_is_refused(rules: list[Rule]) -> None:
    with pytest.raises(InvalidPolicy):
        check_rules(rules, LOCKED, platform=False)


def test_fr_pii_03_the_platform_policy_must_cover_every_type() -> None:
    with pytest.raises(InvalidPolicy, match="PERSON"):
        check_rules([r for r in PLATFORM_RULES if r.entity != "PERSON"], LOCKED, platform=True)
    with pytest.raises(InvalidPolicy):
        check_rules(PLATFORM_RULES, {"PERSON": A.PARTIAL}, platform=True)
    with pytest.raises(InvalidPolicy):
        check_rules(PLATFORM_RULES, {"IN_PAN": A.KEEP}, platform=True)


def test_fr_pii_11_strictest_and_label_matters() -> None:
    policy = PolicySet(organisation=_r(A.KEEP, L.EMPLOYEE) + _r(A.ALIAS, None))
    assert policy.label_matters("PERSON") and policy.strictest("PERSON").action == A.ALIAS
    assert not policy.label_matters("PHONE_NUMBER")
    # The lock levels the difference out, so nobody has to be asked.
    same = PolicySet(organisation=_r(A.KEEP, L.EMPLOYEE, "IN_PAN") + _r(A.PARTIAL, None, "IN_PAN"))
    assert not same.label_matters("IN_PAN")


def test_fr_pii_26_changed_types_compares_what_happens_not_the_rules() -> None:
    old = PolicySet()
    assert changed_types(old, PolicySet(organisation=_r(A.TAG, None))) == set()
    assert changed_types(old, PolicySet(organisation=_r(A.KEEP, L.CUSTOMER))) == {"PERSON"}
    assert changed_types(old, PolicySet(organisation=_r(A.KEEP, None, "IN_PAN"))) == {"IN_PAN"}


@pytest.mark.parametrize(
    ("entity", "value", "shown"),
    [
        ("PHONE_NUMBER", "+91 98765 43210", "+XX XXXXX X3210"),
        ("CREDIT_CARD", "4111-1111-1111-1111", "XXXX-XXXX-XXXX-1111"),
        ("IN_PAN", "ABCDE1234F", "XXXXXX234F"),
        ("IN_AADHAAR", "2345 6789 0124", "XXXX XXXX 0124"),
        ("PHONE_NUMBER", "1234567", "<PHONE_NUMBER>"),
        ("PHONE_NUMBER", "12345678", "XXXX5678"),
        ("EMAIL_ADDRESS", "ravi.kumar@corp.example", "r***@corp.example"),
        ("EMAIL_ADDRESS", "r@corp.example", "<EMAIL_ADDRESS>"),
        ("EMAIL_ADDRESS", "no-at-sign", "<EMAIL_ADDRESS>"),
        ("IN_UPI_ID", "ravi@okaxis", "***@okaxis"),
        ("IN_UPI_ID", "@", "<IN_UPI_ID>"),
    ],
)
def test_ac_pii_03_partial(entity: str, value: str, shown: str) -> None:
    assert partial(entity, value) == shown


def test_ac_pii_03_fr_pii_07_aliases_ignore_case_and_spacing() -> None:
    a = Aliases("A7F3")
    assert a.alias("PERSON", "Ravi Kumar") == "PERSON_1-A7F3"
    assert a.alias("PERSON", "RAVI  kumar") == "PERSON_1-A7F3"
    assert a.alias("PERSON", "R. Kumar") == "PERSON_2-A7F3"
    assert a.alias("PHONE_NUMBER", "98765 43210") == "PHONE_NUMBER_1-A7F3"
    assert a.alias("PHONE_NUMBER", "9876543210") == "PHONE_NUMBER_1-A7F3"


def test_fr_pii_06_keep_and_tag() -> None:
    a = Aliases("A7F3")
    assert replacement("PERSON", A.KEEP, "Ravi Kumar", a) is None
    assert replacement("PERSON", A.TAG, "Ravi Kumar", a) == "<PERSON>"


def test_neighbours_share_a_tag_but_never_an_alias() -> None:
    text = "Ravi Kumar and"
    two = [Edit(0, 4, "<PERSON>"), Edit(5, 10, "<PERSON>")]
    assert apply(text, merge(text, two)) == "<PERSON> and"
    names = [Edit(0, 4, "PERSON_1-A"), Edit(5, 10, "PERSON_1-A")]
    assert apply(text, merge(text, names)) == "PERSON_1-A PERSON_1-A and"
    assert apply(text, merge(text, two), 11) == "and"
