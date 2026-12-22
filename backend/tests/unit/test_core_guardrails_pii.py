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


TABLE = (
    "| Risk ID | Description | Amount | Status |\n"
    "|---|---|---|---|\n"
    "| RSK-003 | Sanctions screening | Rs 4,99,000 | Closed |\n"
    "| ALRT-2291 | Cash deposits | INR 2,50,000 | Alert |"
)


@sync
async def test_d_0138_codes_are_not_person_and_table_rows_survive() -> None:
    out = await REDACTOR.redact_texts([TABLE, "RSK-003 raised for review."])
    assert out.texts == [TABLE, "RSK-003 raised for review."]
    assert out.entities == []


@sync
async def test_d_0138_table_cell_redacted_without_breaking_row() -> None:
    table = "| ID | Owner |\n|---|---|\n| RSK-003 | owner jane.doe@example.com |"
    out = await REDACTOR.redact_texts([table])
    lines = out.texts[0].split("\n")
    assert lines[2] == "| RSK-003 | owner <EMAIL_ADDRESS> |"
    assert [line.count("|") for line in lines] == [3, 3, 3]


@sync
async def test_d_0138_indian_identifiers_redacted() -> None:
    text = (
        "PAN ABCPE1234F, Aadhaar 2345 6789 0124, UPI ravi.k@okhdfc, IFSC HDFC0001234, "
        "mail ravi@example.com"
    )
    out = await REDACTOR.redact_texts([text])
    for value in ("ABCPE1234F", "2345 6789 0124", "ravi.k@okhdfc", "HDFC0001234"):
        assert value not in out.texts[0]
    assert "<EMAIL_ADDRESS>" in out.texts[0]
    assert {"IN_PAN", "IN_AADHAAR", "IN_UPI_ID", "IN_IFSC", "EMAIL_ADDRESS"} <= set(out.entities)


@sync
async def test_d_0138_weak_pattern_guesses_ignored() -> None:
    # A bare number with no context scored 0.01-0.05 as US_DRIVER_LICENSE/US_BANK_NUMBER.
    out = await REDACTOR.redact_texts(["Batch 004512345678 closed"])
    assert out.texts == ["Batch 004512345678 closed"]


KYC = (
    "It applies to every product that holds or moves customer money: the Meridora Wallet, "
    "the Merchant Acquiring service, Personal Credit Lines and the Cross-Border Remittance "
    "service."
)


@sync
async def test_fr_ck2_04_product_after_article_is_not_a_person() -> None:
    out = await REDACTOR.redact_texts([KYC])  # RC-POL-001 v3.1/v3.2 eval leftover
    assert out.texts == [KYC]


@sync
async def test_fr_ck2_04_allow_terms_never_redacted_but_names_still_are() -> None:
    redactor = PresidioTextRedactor(allow_terms=["Meridora", " "])
    text = "Issued by Meridora Financial. Contact Priya Sharma for questions."
    out = await redactor.redact_texts([text])
    assert "Meridora Financial" in out.texts[0]
    assert "Priya Sharma" not in out.texts[0] and "<PERSON>" in out.texts[0]


@sync
async def test_fr_ck2_04_allow_terms_match_whole_words_only() -> None:
    redactor = PresidioTextRedactor(allow_terms=["Pri", "Sharm"])
    out = await redactor.redact_texts(["Contact Priya Sharma for questions."])
    assert "Priya Sharma" not in out.texts[0]
