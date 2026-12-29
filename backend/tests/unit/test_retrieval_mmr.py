"""FR-RET-05, AC-RET-04: MMR selection (pure)."""

from app.modules.retrieval.mmr import mmr


def test_ac_ret_04_near_duplicate_dropped_for_different_relevant() -> None:
    vectors = [[1.0, 0.0], [0.99, 0.01], [0.0, 1.0]]
    relevance = [1.0, 0.95, 0.8]
    assert mmr(relevance, vectors, k=2, lam=0.7) == [0, 2]


def test_fr_ret_05_lambda_one_is_pure_relevance() -> None:
    vectors = [[1.0, 0.0], [0.99, 0.01], [0.0, 1.0]]
    assert mmr([1.0, 0.95, 0.8], vectors, k=3, lam=1.0) == [0, 1, 2]


def test_fr_ret_05_k_larger_than_input_and_empty() -> None:
    assert mmr([0.5], [[1.0, 0.0]], k=8, lam=0.7) == [0]
    assert mmr([], [], k=8, lam=0.7) == []


def test_fr_ret_05_zero_vector_does_not_crash() -> None:
    assert mmr([0.9, 0.1], [[0.0, 0.0], [1.0, 0.0]], k=2, lam=0.7) == [0, 1]
