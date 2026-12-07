"""The models a session's lead can run on: the LEAD_MODELS entries whose provider has a key."""

from dataclasses import dataclass

from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider

from app.config import get_settings

PROVIDERS = ("verda", "anthropic")


@dataclass(frozen=True)
class Choice:
    id: str  # "verda:glm-5-4"
    provider: str
    name: str


def _key(provider: str) -> str:
    st = get_settings()
    secret = st.verda_inference_key if provider == "verda" else st.anthropic_api_key
    return secret.get_secret_value()


def choices() -> list[Choice]:
    out = []
    for entry in get_settings().lead_models.split(","):
        provider, _, name = entry.strip().partition(":")
        if provider in PROVIDERS and name and _key(provider):
            out.append(Choice(f"{provider}:{name}", provider, name))
    return out


def model(choice_id: str) -> Model:
    """The model behind a picker id. A session keeps its id after LEAD_MODELS or a key changes,
    so the error names what is missing."""
    found = next((c for c in choices() if c.id == choice_id), None)
    if found is None:
        raise LookupError(
            f"{choice_id} is not offered: it is not in LEAD_MODELS, or its provider has no key"
        )
    if found.provider == "anthropic":
        return AnthropicModel(found.name, provider=AnthropicProvider(api_key=_key("anthropic")))
    provider = OpenAIProvider(
        base_url=get_settings().verda_inference_base_url, api_key=_key("verda")
    )
    return OpenAIChatModel(found.name, provider=provider)
