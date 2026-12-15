"""Fast control-call model (D-0109): same provider, None when unset."""

from app.core.ai.llm import OllamaLLM, OpenAICompatLLM, build_fast_llm
from app.core.config import Settings
from tests.unit.settings_fakes import make_settings


def _settings(**kw: object) -> Settings:
    return make_settings(**kw)


def test_unset_fast_model_is_none() -> None:
    assert build_fast_llm(_settings()) is None
    assert build_fast_llm(_settings(llm_fast_model="")) is None


def test_local_fast_model() -> None:
    llm = build_fast_llm(_settings(llm_fast_model="qwen2.5:3b-instruct"))
    assert isinstance(llm, OllamaLLM) and llm.model == "qwen2.5:3b-instruct"


def test_openai_fast_model() -> None:
    llm = build_fast_llm(
        _settings(
            llm_provider="openai", openai_api_key="sk-test", llm_openai_fast_model="gpt-4.1-nano"
        )
    )
    assert isinstance(llm, OpenAICompatLLM) and llm.model == "gpt-4.1-nano"
