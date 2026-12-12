"""Spec 005 plan "Settings": retrieval and rerank settings (D-0079..D-0081)."""

import pytest

from app.core.config import REQUIRED_ENV, ConfigError, load_settings
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import ENV


def test_fr_ret_03_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, ENV)
    s = load_settings()
    assert (s.retrieval_prefetch, s.retrieval_candidates, s.retrieval_final_k) == (50, 20, 8)
    assert s.retrieval_mmr_lambda == 0.7
    assert s.retrieval_max_query_chars == 2000
    assert (s.rerank_provider, s.rerank_model, s.rerank_timeout_s) == ("cohere", "rerank-v3.5", 0.6)
    assert s.cohere_api_key is None


def test_fr_ret_04_cohere_key_optional_and_blank_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "COHERE_API_KEY" not in REQUIRED_ENV
    _set_env(monkeypatch, {**ENV, "COHERE_API_KEY": "  "})
    assert load_settings().cohere_api_key is None


@pytest.mark.parametrize(
    "override",
    [
        {"RETRIEVAL_FINAL_K": "30"},
        {"RETRIEVAL_CANDIDATES": "60"},
        {"RETRIEVAL_MMR_LAMBDA": "1.5"},
        {"RERANK_TIMEOUT_S": "0"},
    ],
)
def test_fr_ret_03_funnel_must_narrow(
    monkeypatch: pytest.MonkeyPatch, override: dict[str, str]
) -> None:
    _set_env(monkeypatch, {**ENV, **override})
    with pytest.raises(ConfigError):
        load_settings()
