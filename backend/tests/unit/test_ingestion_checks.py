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
    assert [c.name for c in checks] == ["malware", "parsing", "prompt_injection", "pii"]
    assert [(c.result, c.detail) for c in checks] == expected
