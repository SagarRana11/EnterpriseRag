"""FR-CHK-05 / NFR-CHK-03: chunking and indexing settings (spec 004 plan "Settings")."""

import pytest

from app.core.config import REQUIRED_ENV, ConfigError, load_settings
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import ENV


def test_fr_chk_05_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, ENV)
    s = load_settings()
    # D-0075: local Qwen3-Embedding-0.6B on Ollama until OpenAI is switched on.
    assert (s.embed_provider, s.embed_model, s.embed_dim, s.embed_batch) == (
        "local",
        "qwen3-embedding:0.6b",
        1024,
        100,
    )
    assert s.embed_base_url == "http://localhost:11434/v1"
    assert (s.chunk_tokens, s.chunk_overlap) == (512, 64)
    assert (s.qdrant_collection, s.index_max_retries, s.index_sweep_minutes) == ("chunks", 3, 5)
    assert s.openai_api_key is None


def test_fr_chk_05_openai_key_optional_and_blank_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "OPENAI_API_KEY" not in REQUIRED_ENV
    _set_env(monkeypatch, {**ENV, "OPENAI_API_KEY": "  "})
    assert load_settings().openai_api_key is None


def test_fr_chk_05_openai_key_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**ENV, "OPENAI_API_KEY": "sk-secret-value"})
    s = load_settings()
    assert "sk-secret-value" not in repr(s)
    assert s.openai_api_key is not None
    assert s.openai_api_key.get_secret_value() == "sk-secret-value"


@pytest.mark.parametrize("value", ["0", "2049", "abc"])
def test_nfr_chk_03_embed_batch_bounds(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    _set_env(monkeypatch, {**ENV, "EMBED_BATCH": value})
    with pytest.raises(ConfigError, match="EMBED_BATCH"):
        load_settings()


@pytest.mark.parametrize(("tokens", "overlap"), [("64", "64"), ("100", "200")])
def test_fr_chk_05_overlap_below_chunk(
    monkeypatch: pytest.MonkeyPatch, tokens: str, overlap: str
) -> None:
    _set_env(monkeypatch, {**ENV, "CHUNK_TOKENS": tokens, "CHUNK_OVERLAP": overlap})
    with pytest.raises(ConfigError, match="CHUNK_OVERLAP"):
        load_settings()


def test_d_0075_embed_provider_must_be_known(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**ENV, "EMBED_PROVIDER": "cohere"})
    with pytest.raises(ConfigError):
        load_settings()
