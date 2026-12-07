import pytest
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel

from app import picker
from app.config import get_settings


def keys(monkeypatch, verda: str, anthropic: str) -> None:
    monkeypatch.setenv("VERDA_INFERENCE_KEY", verda)
    monkeypatch.setenv("ANTHROPIC_API_KEY", anthropic)
    get_settings.cache_clear()


def test_a_model_is_offered_only_while_its_provider_has_a_key(monkeypatch):
    monkeypatch.setenv("LEAD_MODELS", "verda:glm-5-4, anthropic:claude-sonnet-5-5,other:x,verda:")
    keys(monkeypatch, verda="v", anthropic="")
    assert [c.id for c in picker.choices()] == ["verda:glm-5-4"]
    keys(monkeypatch, verda="v", anthropic="a")
    assert [c.id for c in picker.choices()] == ["verda:glm-5-4", "anthropic:claude-sonnet-5-5"]
    assert picker.choices()[1] == picker.Choice(
        "anthropic:claude-sonnet-5-5", "anthropic", "claude-sonnet-5-5"
    )


def test_each_provider_gets_its_own_model_class(monkeypatch):
    keys(monkeypatch, verda="v", anthropic="a")
    assert isinstance(picker.model("anthropic:claude-sonnet-5-5"), AnthropicModel)
    verda = picker.model("verda:glm-5-4")
    assert isinstance(verda, OpenAIChatModel) and verda.model_name == "glm-5-4"
    assert str(verda.client.base_url).rstrip("/") == get_settings().verda_inference_base_url


def test_a_model_that_is_not_offered_is_refused_by_name(monkeypatch):
    keys(monkeypatch, verda="", anthropic="a")
    with pytest.raises(LookupError, match="verda:glm-5-4 is not offered"):
        picker.model("verda:glm-5-4")
