"""FR-ING-17, AC-ING-12: per-check report computed from stored version fields."""

import pytest

from app.modules.ingestion.checks import compute_checks
from app.modules.ingestion.models import VersionStatus

S = VersionStatus
MAL = "Rejected: malware detected"
PARSE = "Failed: the document could not be parsed"
MISSING = "Failed: the original file is missing"
JB = "Prompt-injection rule matched: jailbreak"
RO = "Prompt-injection rule matched: role_override"

P, OK, ISSUE, NR, FAIL = "pending", "passed", "issue_found", "not_run", "failed"

CASES = {
    "pending": (S.PENDING, 0, None, None, [], [(P, None), (P, None), (P, None), (P, None)]),
    "processing_after_scan": (
        S.PROCESSING,
        1,
        None,
        None,
        [],
        [(OK, None), (P, None), (P, None), (P, None)],
    ),
    "malware": (
        S.REJECTED,
        0,
        MAL,
        None,
        [],
        [(ISSUE, "Malware detected"), (NR, None), (NR, None), (NR, None)],
    ),
    "test_ac_ing_12_admin_rejected_is_not_malware": (
        S.REJECTED,
        1,
        None,
        JB,
        ["EMAIL_ADDRESS"],
        [
            (OK, None),
            (OK, None),
            (ISSUE, "Rule jailbreak matched; rejected by Admin"),
            (ISSUE, "PII redacted: EMAIL_ADDRESS"),
        ],
    ),
    "parse_failed": (
        S.FAILED,
        4,
        PARSE,
        None,
        [],
        [(OK, None), (FAIL, PARSE), (NR, None), (NR, None)],
    ),
    "failed_before_scan": (
        S.FAILED,
        0,
        MISSING,
        None,
        [],
        [(FAIL, MISSING), (NR, None), (NR, None), (NR, None)],
    ),
    "retries_exhausted_before_parse": (
        S.FAILED,
        5,
        PARSE,
        None,
        [],
        [(OK, None), (FAIL, PARSE), (NR, None), (NR, None)],
    ),
    "quarantined": (
        S.QUARANTINED,
        1,
        None,
        RO,
        [],
        [
            (OK, None),
            (OK, None),
            (ISSUE, "Rule role_override matched; awaiting Admin decision"),
            (OK, None),
        ],
    ),
    "ready_clean": (S.READY, 1, None, None, [], [(OK, None)] * 4),
    "ready_pii": (
        S.READY,
        1,
        None,
        None,
        ["PHONE_NUMBER", "EMAIL_ADDRESS"],
        [(OK, None), (OK, None), (OK, None), (ISSUE, "PII redacted: EMAIL_ADDRESS, PHONE_NUMBER")],
    ),
    "ready_after_approval": (
        S.READY,
        1,
        None,
        JB,
        [],
        [(OK, None), (OK, None), (OK, "Rule jailbreak matched; approved by Admin"), (OK, None)],
    ),
}


@pytest.mark.parametrize("case", list(CASES), ids=list(CASES))
def test_ac_ing_12_mapping(case: str) -> None:
    status, attempts, error, reason, pii, expected = CASES[case]
    checks = compute_checks(status, attempts, error, reason, pii)
    assert [c.name for c in checks] == [
        "malware",
        "parsing",
        "prompt_injection",
        "pii",
        "picture_description",
    ]
    assert [(c.result, c.detail) for c in checks[:4]] == expected
    pii_state = expected[3][0]
    # No counts stored: mirrors pii while pending/not run, else no pictures.
    figure = pii_state if pii_state in ("pending", "not_run") else "not_run"
    assert (checks[4].result, checks[4].detail) == (figure, None)


@pytest.mark.parametrize(
    ("total", "described", "expected"),
    [
        (None, None, ("not_run", None)),
        (0, 0, ("not_run", None)),
        (4, 4, ("passed", None)),
        (7, 3, ("issue_found", "3 of 7 pictures described")),
    ],
)
def test_ac_fig_03_picture_description_check(
    total: int | None, described: int | None, expected: tuple[str, str | None]
) -> None:
    check = compute_checks(S.READY, 1, None, None, [], total, described)[-1]
    assert check.name == "picture_description"
    assert (check.result, check.detail) == expected
    pending = compute_checks(S.PROCESSING, 1, None, None, [], 3, 1)[-1]
    assert pending.result == "pending"


@pytest.mark.parametrize(
    ("incomplete", "reviewed", "expected"),
    [
        (False, False, (ISSUE, "Suspicious: aimed at an AI; flagged for Admin review")),
        (True, False, ("incomplete", "Not fully checked")),
        (True, True, (OK, "Marked safe by a manager")),
        (False, True, (OK, "Marked safe by a manager")),
    ],
)
def test_ac_rrv_04_suspicious_check(
    incomplete: bool, reviewed: bool, expected: tuple[str, str]
) -> None:
    check = compute_checks(
        S.READY,
        1,
        None,
        None,
        [],
        injection_risk="suspicious",
        injection_reason="aimed at an AI",
        injection_incomplete=incomplete,
        injection_reviewed=reviewed,
    )[2]
    assert (check.name, check.result, check.detail) == ("prompt_injection", *expected)
