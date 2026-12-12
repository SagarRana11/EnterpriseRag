"""FR-RET-11, D-0080: shared Presidio text redactor (moved from ingestion, D-0051/D-0052 types)."""

from app.core.guardrails.pii import PresidioTextRedactor
from tests.unit.auth_fakes import sync

REDACTOR = PresidioTextRedactor()


@sync
async def test_fr_ret_11_email_and_phone_redacted_types_recorded() -> None:
    out = await REDACTOR.redact_texts(
        ["mail jane.doe@example.com or call 212-555-0187 about leave", "no pii here"]
    )
    assert "jane.doe@example.com" not in out.texts[0]
    assert "212-555-0187" not in out.texts[0]
    assert "<EMAIL_ADDRESS>" in out.texts[0] and "<PHONE_NUMBER>" in out.texts[0]
    assert out.texts[1] == "no pii here"
    assert {"EMAIL_ADDRESS", "PHONE_NUMBER"} <= set(out.entities)


@sync
async def test_fr_ret_11_empty_input() -> None:
    out = await REDACTOR.redact_texts([])
    assert (out.texts, out.entities) == ([], [])
