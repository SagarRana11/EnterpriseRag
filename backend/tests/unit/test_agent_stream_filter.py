"""D-0101 / AC-AGT-05: citation markers and the outcome tail never reach the user, also when
split across streamed pieces."""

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
