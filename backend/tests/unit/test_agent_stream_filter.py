"""D-0101 / AC-AGT-05: citation markers and the outcome tail never reach the user, also when
split across streamed pieces."""

import time

import pytest

from app.modules.agent.stream_filter import AnswerFilter

RAW = "Leave is 24 days [1, 2]. Parking is free [3].\n<<OUTCOME: partial>>"


def _run(pieces: list[str]) -> tuple[str, AnswerFilter]:
    f = AnswerFilter()
    out = "".join(f.feed(p) for p in pieces) + f.finish()
    return out, f


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 100])
def test_ac_agt_05_markers_and_tail_stripped_any_split(size: int) -> None:
    out, f = _run([RAW[i : i + size] for i in range(0, len(RAW), size)])
    assert out == "Leave is 24 days. Parking is free."
    assert f.answer == out
    assert f.cited(3) == [1, 2, 3] and f.cited(2) == [1, 2]
    assert f.outcome_label() == "partial"


def test_fr_agt_06_plain_brackets_without_numbers_kept() -> None:
    out, _ = _run(["See [appendix] for", " details."])
    assert out == "See [appendix] for details."


@pytest.mark.parametrize(
    ("raw", "cited"),
    [("A [1-3].", [1, 2, 3]), ("A [2–3].", [2, 3]), ("A [^1].", [1]), ("A [Source 2].", [2])],
)
def test_d_0101_other_marker_forms_stripped(raw: str, cited: list[int]) -> None:
    out, f = _run([raw[i : i + 2] for i in range(0, len(raw), 2)])
    assert out == "A." and f.cited(5) == cited


@pytest.mark.parametrize("size", [1, 2, 3, 4, 7, 11, 200])
@pytest.mark.parametrize(
    ("raw", "expected", "cited"),
    [
        ("According to [1], loans are late.", "According to the documents, loans are late.", [1]),
        ("Yes. Based on [1, 2], it is.", "Yes. Based on the documents, it is.", [1, 2]),
        ("According to [1], [2], and [3], no.", "According to the documents, no.", [1, 2, 3]),
        ("Graded according to [1], [2] and [3].", "Graded according to the documents.", [1, 2, 3]),
        ("According to passage [1] loans go.", "According to the documents loans go.", [1]),
        (
            "According to [1] and the policy, no.",
            "According to the documents and the policy, no.",
            [1],
        ),
        ("- As mentioned in [2], no.", "- As mentioned in the documents, no.", [2]),
        ("**According to [1]**, no.", "**According to the documents**, no.", [1]),
        ("It is as described in [1].", "It is as described in the documents.", [1]),
        ("However, based on [1], no.", "However, based on the documents, no.", [1]),
        ("Based upon [1], no.", "Based upon the documents, no.", [1]),
        ("As discussed in [1], no.", "As discussed in the documents, no.", [1]),
        ("As stated by [1], no.", "As stated by the documents, no.", [1]),
        ("According to [1] the cap is 5.", "According to the documents the cap is 5.", [1]),
        ("It is listed in [1]\n\nThe cap.", "It is listed in the documents\n\nThe cap.", [1]),
        (
            "As for what I found, based on [1], no.",
            "As for what I found, based on the documents, no.",
            [1],
        ),
        (
            "What it covers is described in [1].",
            "What it covers is described in the documents.",
            [1],
        ),
        ("What is it? Based on [1], no.", "What is it? Based on the documents, no.", [1]),
        ("As seen in [1], no.", "As seen in the documents, no.", [1]),
        ("As set forth in [1], no.", "As set forth in the documents, no.", [1]),
        # The noun is there already, so only the marker goes.
        ("As stated in the document [1].", "As stated in the document.", [1]),
        ("Based on the context [1] provided, no.", "Based on the context provided, no.", [1]),
        ("According to [1] Credit Policy, no.", "According to Credit Policy, no.", [1]),
        ("According to [1] section 3, no.", "According to section 3, no.", [1]),
        ("I cannot see what it is based on [1].", "I cannot see what it is based on.", [1]),
        ("According to the OCC, no [1].", "According to the OCC, no.", [1]),
        (
            "The rate is based on income [1], as agreed.",
            "The rate is based on income, as agreed.",
            [1],
        ),
    ],
)
def test_ac_agt_05_a_marker_used_as_a_noun_leaves_a_whole_sentence(
    raw: str, expected: str, cited: list[int], size: int
) -> None:
    text = raw + "\n<<OUTCOME: answered>>"
    out, f = _run([text[i : i + size] for i in range(0, len(text), size)])
    assert out == f.answer == expected
    assert f.cited(3) == cited


def test_ac_agt_05_ordinary_text_is_not_held_back() -> None:
    f = AnswerFilter()
    text = "According to the credit policy of the bank, loans are"
    assert f.feed(text) == text


def test_ac_agt_05_repeating_output_is_filtered_fast() -> None:
    start = time.perf_counter()
    for text in ("a, b, " * 700, "as " * 1400, "per [1] and " * 350):
        _run([text[i : i + 4] for i in range(0, len(text), 4)])
    assert time.perf_counter() - start < 5
