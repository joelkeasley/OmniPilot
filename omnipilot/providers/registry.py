"""Factory for instantiating configured LLM providers."""

from __future__ import annotations

from omnipilot.config import ProviderConfig
from omnipilot.providers.anthropic_provider import AnthropicProvider
from omnipilot.providers.base import LLMProvider
from omnipilot.providers.openai_compat import OpenAICompatProvider


def create_provider(config: ProviderConfig) -> LLMProvider:
    if config.kind == "anthropic":
        return AnthropicProvider(config)
    return OpenAICompatProvider(config)
