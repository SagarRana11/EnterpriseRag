"""FR-ING-23: a signature is not a heading."""

import pytest

from app.modules.ingestion.parsing import _Rec, _signatures_to_text


def _kind(name: str, below: str, top: float = 25, page: int = 1, below_kind: str = "text") -> str:
    recs = [
        _Rec("heading", name, 1, (1, 0, 5, 100, 20)),
        _Rec(below_kind, below, page, (page, 0, top, 100, top + 10)),
    ]
    _signatures_to_text(recs)
    return recs[0].kind


@pytest.mark.parametrize(
    "below",
    ["Signature of the employee", "Signature", "Signed by", "Authorised Signatory", "SIGNATURE"],
)
def test_ac_ing_18_name_above_a_signature_line_is_text(below: str) -> None:
    assert _kind("Lakshmi N.", below) == "text"


@pytest.mark.parametrize(
    ("name", "below"),
    [
        ("Employee Declaration", "Signature of the employee"),
        ("Approval Signatures", "Signed by"),
        ("Declaration", "Signature of the employee"),
        ("4. Pay", "Signature of the employee"),
        ("Rules for signing", "Signature of the employee"),
        ("Digital Signing", "Signature of the employee is needed on every page of the form."),
        ("Lakshmi N.", "Employee since 2019"),
        ("Lakshmi N.", "Signatures and stamps"),
    ],
)
def test_ac_ing_18_real_headings_stay(name: str, below: str) -> None:
    assert _kind(name, below) == "heading"


def test_ac_ing_18_signature_line_must_be_just_below() -> None:
    assert _kind("Lakshmi N.", "Signature", top=200) == "heading"
    assert _kind("Lakshmi N.", "Signature", page=2) == "heading"
    assert _kind("Lakshmi N.", "Signature", below_kind="table") == "heading"


def test_ac_ing_18_no_geometry_leaves_headings() -> None:
    recs = [_Rec("heading", "Lakshmi N.", None, None), _Rec("text", "Signature", None, None)]
    _signatures_to_text(recs)
    assert recs[0].kind == "heading"
