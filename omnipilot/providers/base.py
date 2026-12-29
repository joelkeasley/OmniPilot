"""Unified AI provider types and abstract interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ImageAttachment:
    mime_type: str  # e.g. "image/jpeg" or "image/png"
    base64_data: str


@dataclass
class ChatMessage:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str = ""
    images: list[ImageAttachment] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    raw: dict[str, Any] = field(default_factory=dict)


class ProviderError(RuntimeError):
    """Raised when an LLM provider call fails."""


class LLMProvider(ABC):
    """Base interface implemented by all AI provider adapters."""

    @abstractmethod
    def chat(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Send a chat completion request and return a normalized response."""

    def list_models(self) -> list[str]:
        """Return available model identifiers if the backend supports discovery."""
        return []

    def cancel(self) -> None:
        """Abort any in-flight provider request if supported."""
        return None
