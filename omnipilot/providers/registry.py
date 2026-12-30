"""Factory for instantiating configured LLM providers."""

from __future__ import annotations

from omnipilot.config import ProviderConfig
from omnipilot.providers.anthropic_provider import AnthropicProvider
from omnipilot.providers.base import LLMProvider
from omnipilot.providers.openai_compat import OpenAICompatProvider
from omnipilot.providers.openai_responses import OpenAIResponsesProvider


def create_provider(config: ProviderConfig) -> LLMProvider:
    if config.kind == "anthropic":
        return AnthropicProvider(config)
    if config.kind == "chatgpt_oauth":
        return OpenAIResponsesProvider(config)
    return OpenAICompatProvider(config)
