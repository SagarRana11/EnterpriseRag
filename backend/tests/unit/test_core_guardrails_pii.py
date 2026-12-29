"""FR-RET-11, D-0080: shared Presidio text redactor (moved from ingestion, D-0051/D-0052 types)."""

import pytest

from app.core.guardrails.pii import PresidioTextRedactor
from tests.unit.auth_fakes import sync
from tests.unit.name_fakes import ListedNames

# People, and the terms a name model once took for people (D-0138 to D-0201): the rules decide.
NAMES = ListedNames(
    "John Smith",
    "Priya Sharma",
    "Meridora Financial",
    "the Meridora Wallet",
    "Legal Heirs",
    "C. Overdrafts",
    "KYC Number",
    "Ageas Retail",
    "Skipton Building",
    "Annex I-C",
    "RSK-003",
    "Delhi NCR",
    "Tamil Nadu",
    "Navi Mumbai",
    "West Bengal",
)
REDACTOR = PresidioTextRedactor(NAMES)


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
    redactor = PresidioTextRedactor(NAMES, allow_terms=["Meridora", " "])
    text = "Issued by Meridora Financial. Contact Priya Sharma for questions."
    out = await redactor.redact_texts([text])
    assert "Meridora Financial" in out.texts[0]
    assert "Priya Sharma" not in out.texts[0] and "<PERSON>" in out.texts[0]


@sync
async def test_fr_ck2_04_allow_terms_match_whole_words_only() -> None:
    redactor = PresidioTextRedactor(NAMES, allow_terms=["Pri", "Sharm"])
    out = await redactor.redact_texts(["Contact Priya Sharma for questions."])
    assert "Priya Sharma" not in out.texts[0]


# D-0188: false matches found in published bank documents (docs/retail-banking-real).
@pytest.mark.parametrize(
    "text",
    PUBLISHED := [
        "Prevention of Money Laundering by the Government",
        "3.2.1.1 Simplified procedure for settlement",
        "Bank@Post is offered at 1,900 post offices",
        "Opportunities@RBI",
        "| Coutts & Company | 1648 | 16.85 | 164992 |",
        "Instruction Circular 05319-2024 dated 27.12.2024",
        "Circular 09/2025-26 dated 02/05/2025",
        "| Ageas Retail Limited | 7 |",
        "| Skipton Building Society | 7 |",
        "Papers as in Annex I-C are needed",
        "Call us at 1-800-935-9935 to opt out",
        "Call 888-868-8618 at any time",
        "Call 1800 1600 or 1800 202 6161 toll free",
        "Call 0800 111 6768 for help",
    ],
)
@sync
async def test_d_0188_published_text_is_kept(text: str) -> None:
    assert (await REDACTOR.redact_texts([text])).texts == [text]


@sync
async def test_d_0188_a_term_the_document_also_writes_in_lower_case_is_no_name() -> None:
    texts = ["Legal Heirs", "C. Overdrafts", "KYC Number", "the legal heirs, overdrafts, a number"]
    assert (await REDACTOR.redact_texts(texts)).texts == texts


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("PAN of the customer: ABCPE1234F", "ABCPE1234F"),
        ("The server 192.168.10.24 was used", "192.168.10.24"),
        ("Pay to rahul.sharma@okhdfcbank today", "rahul.sharma@okhdfcbank"),
        ("Pay to RAHUL@YBL today", "RAHUL@YBL"),
        ("My phone number is +91 98765 43210", "98765 43210"),
        # Indian mobiles that start like a US toll-free number.
        ("My mobile phone number is 8885551234", "8885551234"),
        ("My mobile phone number is +91 88855 51234", "88855 51234"),
        ("Contact John Smith, Acme Limited", "John Smith"),
        ("John Smith joined Acme Limited", "John Smith"),
        ("The legal heir is Priya Sharma", "Priya Sharma"),
        ("Call 212-487-4444 to reach me", "212-487-4444"),
    ],
)
@sync
async def test_d_0188_personal_data_is_still_masked(text: str, value: str) -> None:
    (out,) = (await REDACTOR.redact_texts([text])).texts
    assert value not in out


@sync
async def test_d_0188_addresses_do_not_make_a_name_a_common_word() -> None:
    texts = [
        "The legal heir is Priya Sharma",
        "priya.sharma@example.com",
        "https://x.in/priya-sharma",
    ]
    assert "Priya Sharma" not in (await REDACTOR.redact_texts(texts)).texts[0]


@pytest.mark.parametrize(
    "text",
    [
        "Delhi NCR (0.99)",
        "| Grade | Delhi NCR (0.99) - Min | Tamil Nadu |",
        "Navi Mumbai (0.99)",
        "West Bengal (0.99)",
    ],
)
@sync
async def test_d_0201_place_names_are_kept(text: str) -> None:
    out = await REDACTOR.redact_texts([text])
    assert out.texts == [text]


@sync
async def test_d_0201_a_name_next_to_a_place_is_still_redacted() -> None:
    out = await REDACTOR.redact_texts(["Contact Priya Sharma in Delhi NCR."])
    assert "Priya Sharma" not in out.texts[0]
