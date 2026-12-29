"""D-0209: the real name model on headings and names that the small spaCy model got wrong.
Downloads about 1.3 GB on the first run."""

import pytest

from app.core.guardrails.names import OnnxNameFinder
from app.core.guardrails.pii import PresidioTextRedactor
from tests.unit.auth_fakes import sync
from tests.unit.test_core_guardrails_pii import KYC, PUBLISHED, TABLE

pytestmark = pytest.mark.integration

REDACTOR = PresidioTextRedactor(names=OnnxNameFinder())


@sync
async def test_d_0209_document_terms_are_kept() -> None:
    texts = [
        "Annex A. Contacts by location",
        "Annex B. Signed confirmation (sample, scanned)",
        "Annex A. Salary bands",
        "2. Joining Meridora",
        "Marital Status",
        "Marking Lien",
        "Counter Check",
        "Probated Will",
        "Financing Framework",
        "Virgin Money",
        "Norwich Union",
        "Delhi NCR (0.99)",
        "Chief Human Resources Officer",
        "| Grade | Branch Head | Uttar Pradesh |",
    ]
    out = await REDACTOR.redact_texts(texts)
    assert out.texts == texts


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Contact Ravi Kumar on 9876543210", "Ravi Kumar"),
        ("Approved by S. Venkataraman, Head of HR", "Venkataraman"),
        ("Owner: Aisha Khan", "Aisha Khan"),
        ("MR. RAJESH GUPTA", "RAJESH GUPTA"),
        ("Contact John Smith, Acme Limited", "John Smith"),
        ("Manager Harpreet Singh Gill signed", "Harpreet Singh Gill"),
        ("| 7 | Nguyen Thi Hoa | Pune |", "Nguyen Thi Hoa"),
        (
            "The policy applies to all staff. " * 120 + "Signed by Priya Sharma today.",
            "Priya Sharma",
        ),
    ],
)
@sync
async def test_d_0209_names_are_masked(text: str, name: str) -> None:
    (out,) = (await REDACTOR.redact_texts([text])).texts
    assert name not in out and "<PERSON>" in out


@sync
async def test_d_0212_published_text_of_earlier_reports_is_kept() -> None:
    texts = [TABLE, KYC, *PUBLISHED]
    for text in texts:
        assert (await REDACTOR.redact_texts([text])).texts == [text]
