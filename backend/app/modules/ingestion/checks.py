"""Per-check report derived from stored version fields (FR-ING-17, AC-ING-12; design
docs/superpowers/specs/2026-12-09-upload-check-report-design.md). A finished version's status
implies which checks ran. While it is processing, `current_step` says how far it is (FR-ING-20).
Checks are listed in the order the pipeline runs them."""

from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.schemas import CheckName, CheckResult, CheckState

S = VersionStatus
# FR-ING-20: the order of `pipeline.process_version`.
STEPS: tuple[CheckName, ...] = (
    "malware",
    "parsing",
    "picture_description",
    "prompt_injection",
    "pii",
)


def _what(reason: str) -> str:
    """quarantine_reason is "Prompt-injection rule matched: <rule>", "Prompt-injection risk:
    malicious" (FR-INJ-09) or an Admin quarantine of a suspicious version (pipeline, service)."""
    if reason.startswith("Prompt-injection rule matched: "):
        return f"Rule {reason.rsplit(': ', 1)[-1] or 'unknown'} matched"
    if reason.startswith("Prompt-injection risk: "):
        return "Rated malicious"
    return "Quarantined by Admin" if reason.startswith("Admin") else "Flagged"


def _pii(entities: list[str]) -> CheckResult:
    if entities:
        return CheckResult(
            name="pii", result="issue_found", detail="PII redacted: " + ", ".join(sorted(entities))
        )
    return CheckResult(name="pii", result="passed")


def compute_checks(
    status: VersionStatus,
    attempts: int,
    error: str | None,
    quarantine_reason: str | None,
    pii_entities: list[str],
    figures_total: int | None = None,
    figures_described: int | None = None,
    injection_risk: str | None = None,
    injection_reason: str | None = None,
    injection_incomplete: bool = False,
    injection_reviewed: bool = False,
    current_step: str | None = None,
    in_review: bool = False,
) -> list[CheckResult]:
    if S(status) == S.PROCESSING and current_step in STEPS:
        finished = [
            CheckResult(name="malware", result="passed"),
            CheckResult(name="parsing", result="passed"),
            _figures(figures_total, figures_described),
            _injection_so_far(injection_risk, injection_reason, injection_incomplete),
        ]
        at = STEPS.index(current_step)
        return [
            *finished[:at],
            CheckResult(name=STEPS[at], result="running"),
            *(CheckResult(name=n, result="pending") for n in STEPS[at + 1 :]),
        ]
    malware, parsing, injection, pii_check = _base_checks(
        status, attempts, error, quarantine_reason, pii_entities, in_review
    )
    ready = S(status) in (S.READY, S.AWAITING_REVIEW)
    if ready and quarantine_reason is None and injection_risk == "suspicious":
        # FR-INJ-12: ready but flagged for Admin review.
        injection = _suspicious(injection_reason, injection_incomplete, injection_reviewed)
    pii = pii_check.result
    if pii in ("pending", "not_run") and not in_review:
        # FR-FIG-07: same pending/not_run rules as `pii`; both run after a successful parse.
        figure = CheckResult(name="picture_description", result=pii)
    else:
        figure = _figures(figures_total, figures_described)
    return [malware, parsing, figure, injection, pii_check]


def _injection_so_far(risk: str | None, reason: str | None, incomplete: bool) -> CheckResult:
    """The scan's result while later steps still run; the status is not decided yet."""
    if risk == "malicious":
        return CheckResult(name="prompt_injection", result="issue_found", detail="Rated malicious")
    if risk == "suspicious":
        return _suspicious(reason, incomplete, reviewed=False)
    return CheckResult(name="prompt_injection", result="passed")


def _suspicious(reason: str | None, incomplete: bool, reviewed: bool) -> CheckResult:
    """FR-RRV-07: a review comes first; an unchecked section is not a finding."""
    if reviewed:
        return CheckResult(
            name="prompt_injection", result="passed", detail="Marked safe by a manager"
        )
    if incomplete:
        return CheckResult(name="prompt_injection", result="incomplete", detail="Not fully checked")
    return CheckResult(
        name="prompt_injection",
        result="issue_found",
        detail=f"Suspicious: {reason or 'no reason given'}; flagged for Admin review",
    )


def _figures(total: int | None, described: int | None) -> CheckResult:
    if not total:
        return CheckResult(name="picture_description", result="not_run")
    if (described or 0) >= total:
        return CheckResult(name="picture_description", result="passed")
    return CheckResult(
        name="picture_description",
        result="issue_found",
        detail=f"{described or 0} of {total} pictures described",
    )


def _base_checks(
    status: VersionStatus,
    attempts: int,
    error: str | None,
    quarantine_reason: str | None,
    pii_entities: list[str],
    in_review: bool,
) -> list[CheckResult]:
    """`in_review`: through the review step and not released by it (FR-PII-12)."""

    def c(name: str, result: CheckState, detail: str | None = None) -> CheckResult:
        return CheckResult(name=name, result=result, detail=detail)  # type: ignore[arg-type]

    # The scan is skipped once a parse run started, so attempts > 0 means it passed.
    scanned = attempts > 0
    status = S(status)
    if status in (S.PENDING, S.PROCESSING):
        return [
            c("malware", "passed" if scanned else "pending"),
            c("parsing", "pending"),
            c("prompt_injection", "pending"),
            c("pii", "pending"),
        ]
    if in_review and quarantine_reason is None and status in (S.AWAITING_REVIEW, S.REJECTED):
        pii = c("pii", "not_run", "Rejected in the review")
        if status == S.AWAITING_REVIEW:
            pii = c("pii", "pending", "Waiting for review")
        return [
            c("malware", "passed"),
            c("parsing", "passed"),
            c("prompt_injection", "passed"),
            pii,
        ]
    if status == S.REJECTED and quarantine_reason is None:
        return [
            c("malware", "issue_found", "Malware detected"),
            c("parsing", "not_run"),
            c("prompt_injection", "not_run"),
            c("pii", "not_run"),
        ]
    if status == S.FAILED and not scanned:
        # Failed before any parse run: the original went missing during the scan.
        return [
            c("malware", "failed", error),
            c("parsing", "not_run"),
            c("prompt_injection", "not_run"),
            c("pii", "not_run"),
        ]
    if status == S.FAILED:
        return [
            c("malware", "passed"),
            c("parsing", "failed", error),
            c("prompt_injection", "not_run"),
            c("pii", "not_run"),
        ]
    if status == S.REJECTED:  # Admin rejected after quarantine (D-0050)
        injection = c(
            "prompt_injection",
            "issue_found",
            f"{_what(quarantine_reason or '')}; rejected by Admin",
        )
    elif status == S.QUARANTINED:
        injection = c(
            "prompt_injection",
            "issue_found",
            f"{_what(quarantine_reason or '')}; awaiting Admin decision",
        )
    elif quarantine_reason:  # ready after Admin approval
        injection = c(
            "prompt_injection",
            "passed",
            f"{_what(quarantine_reason)}; approved by Admin",
        )
    else:
        injection = c("prompt_injection", "passed")
    pii = _pii(pii_entities)
    if in_review:
        pii = c("pii", "not_run") if status == S.REJECTED else c("pii", "pending")
    return [c("malware", "passed"), c("parsing", "passed"), injection, pii]
