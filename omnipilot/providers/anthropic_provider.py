"""Native Anthropic Messages API adapter (pure httpx, no SDK required)."""

from __future__ import annotations

import threading
import uuid
from typing import Any

import httpx

from omnipilot.config import ProviderConfig
from omnipilot.providers.base import (
    ChatMessage,
    LLMProvider,
    LLMResponse,
    ProviderError,
    ToolCall,
)


def _convert_tools(openai_tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not openai_tools:
        return []
    out: list[dict[str, Any]] = []
    for item in openai_tools:
        fn = item.get("function") or {}
        if not fn.get("name"):
            continue
        out.append(
            {
                "name": fn["name"],
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
            }
        )
    return out


class AnthropicProvider(LLMProvider):
    """Adapter for Anthropic's `/v1/messages` API."""

    def __init__(self, config: ProviderConfig, client: httpx.Client | None = None) -> None:
        self.config = config
        self.base_url = config.base_url.rstrip("/")
        self._external_client = client
        self._active_client: httpx.Client | None = None
        self._client_lock = threading.Lock()

    def cancel(self) -> None:
        with self._client_lock:
            client = self._active_client
            self._active_client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-api-key": self.config.resolved_api_key(),
            "anthropic-version": "2023-06-01",
        }

    def chat(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        system_parts: list[str] = []
        converted: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == "system":
                if msg.content:
                    system_parts.append(msg.content)
                continue

            if msg.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": msg.tool_call_id or "",
                    "content": msg.content,
                }
                if converted and converted[-1]["role"] == "user" and isinstance(converted[-1]["content"], list):
                    converted[-1]["content"].append(block)
                else:
                    converted.append({"role": "user", "content": [block]})
                continue

            if msg.role == "assistant":
                blocks: list[dict[str, Any]] = []
                if msg.content:
                    blocks.append({"type": "text", "text": msg.content})
                for tc in msg.tool_calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.id,
                            "name": tc.name,
                            "input": tc.arguments,
                        }
                    )
                converted.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
                continue

            # user message
            user_blocks: list[dict[str, Any]] = []
            if msg.images and self.config.supports_vision:
                for img in msg.images:
                    user_blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": img.mime_type,
                                "data": img.base64_data,
                            },
                        }
                    )
            if msg.content:
                user_blocks.append({"type": "text", "text": msg.content})
            converted.append({"role": "user", "content": user_blocks or msg.content})

        body: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "temperature": self.config.temperature,
            "messages": converted,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        if tools and self.config.supports_tools:
            body["tools"] = _convert_tools(tools)

        url = f"{self.base_url}/v1/messages"
        try:
            if self._external_client is not None:
                resp = self._external_client.post(url, headers=self._headers(), json=body)
            else:
                client = httpx.Client(timeout=self.config.timeout_seconds)
                with self._client_lock:
                    self._active_client = client
                try:
                    resp = client.post(url, headers=self._headers(), json=body)
                finally:
                    with self._client_lock:
                        if self._active_client is client:
                            self._active_client = None
                    client.close()
        except httpx.HTTPError as exc:
            raise ProviderError(f"Failed to reach {self.config.name} at {url}: {exc}") from exc

        if resp.status_code >= 400:
            raise ProviderError(f"{self.config.name} returned HTTP {resp.status_code}: {resp.text[:500]}")

        data = resp.json()
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in data.get("content") or []:
            btype = block.get("type")
            if btype == "text":
                texts.append(block.get("text", ""))
            elif btype == "tool_use":
                calls.append(
                    ToolCall(
                        id=block.get("id") or f"toolu_{uuid.uuid4().hex[:8]}",
                        name=block.get("name", ""),
                        arguments=block.get("input") or {},
                    )
                )

        return LLMResponse(
            content="\n".join(texts).strip(),
            tool_calls=calls,
            finish_reason=data.get("stop_reason") or "stop",
            raw=data,
        )

    def list_models(self) -> list[str]:
        return [
            "claude-3-5-sonnet-latest",
            "claude-3-7-sonnet-latest",
            "claude-3-5-haiku-latest",
            "claude-opus-4-20250514",
        ]
