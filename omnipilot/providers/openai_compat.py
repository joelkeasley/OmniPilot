"""OpenAI-compatible provider adapter.

Works out of the box with:
- Ollama (`http://localhost:11434/v1`)
- LM Studio (`http://localhost:1234/v1`)
- OpenAI / ChatGPT (`https://api.openai.com/v1`)
- OpenRouter (`https://openrouter.ai/api/v1`)
- Groq, vLLM, llama.cpp server, Together, Jan, etc.
"""

from __future__ import annotations

import json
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


def _format_message(msg: ChatMessage, supports_vision: bool) -> dict[str, Any]:
    if msg.role == "tool":
        return {
            "role": "tool",
            "tool_call_id": msg.tool_call_id or "",
            "name": msg.tool_name or "tool",
            "content": msg.content,
        }

    if msg.role == "assistant" and msg.tool_calls:
        payload: dict[str, Any] = {
            "role": "assistant",
            "content": msg.content or None,
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments),
                    },
                }
                for tc in msg.tool_calls
            ],
        }
        return payload

    if msg.images and supports_vision:
        parts: list[dict[str, Any]] = []
        if msg.content:
            parts.append({"type": "text", "text": msg.content})
        for img in msg.images:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{img.mime_type};base64,{img.base64_data}"},
                }
            )
        return {"role": msg.role, "content": parts}

    return {"role": msg.role, "content": msg.content}


def _parse_tool_arguments(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        raw_args = raw_args.strip()
        if not raw_args:
            return {}
        try:
            parsed = json.loads(raw_args)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            return {"_raw": raw_args}
    return {}


class OpenAICompatProvider(LLMProvider):
    """HTTP adapter for any OpenAI `/chat/completions`-compatible endpoint."""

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
        headers = {"Content-Type": "application/json"}
        api_key = self.config.resolved_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _get_client(self) -> httpx.Client:
        if self._external_client is not None:
            return self._external_client
        return httpx.Client(timeout=self.config.timeout_seconds)

    def chat(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        formatted = [_format_message(m, self.config.supports_vision) for m in messages]
        model_lower = self.config.model.strip().lower()
        is_reasoning_or_gpt5 = model_lower.startswith(("o1", "o3", "o4", "gpt-5"))
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": formatted,
        }
        if is_reasoning_or_gpt5:
            body["max_completion_tokens"] = self.config.max_tokens
        else:
            body["temperature"] = self.config.temperature
            body["max_tokens"] = self.config.max_tokens
        if tools and self.config.supports_tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        url = f"{self.base_url}/chat/completions"
        try:
            if self._external_client is not None:
                resp = self._external_client.post(url, headers=self._headers(), json=body)
            else:
                client = self._get_client()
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
            detail = resp.text[:500]
            hint = ""
            if "Multiturn chat is not enabled" in detail:
                hint = (
                    "\nHint: This model does not support multi-turn chat. "
                    "Open Settings → AI Providers and pick a chat model such as gemini-3.5-flash-lite or gemini-helium."
                )
            raise ProviderError(f"{self.config.name} returned HTTP {resp.status_code}: {detail}{hint}")

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(f"{self.config.name} returned no choices: {str(data)[:300]}")

        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "\n".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            ).strip()

        parsed_calls: list[ToolCall] = []
        for raw_call in message.get("tool_calls") or []:
            fn = raw_call.get("function") or {}
            name = fn.get("name") or ""
            if not name:
                continue
            call_id = raw_call.get("id") or f"call_{uuid.uuid4().hex[:8]}"
            args = _parse_tool_arguments(fn.get("arguments"))
            parsed_calls.append(ToolCall(id=call_id, name=name, arguments=args))

        return LLMResponse(
            content=str(content),
            tool_calls=parsed_calls,
            finish_reason=choice.get("finish_reason") or "stop",
            raw=data,
        )

    def list_models(self) -> list[str]:
        models: list[str] = []
        models_url = f"{self.base_url}/models"
        try:
            if self._external_client is not None:
                resp = self._external_client.get(models_url, headers=self._headers())
            else:
                with httpx.Client(timeout=8.0) as client:
                    resp = client.get(models_url, headers=self._headers())
            if resp.status_code == 200:
                payload = resp.json()
                for item in payload.get("data") or []:
                    mid = item.get("id")
                    if mid:
                        models.append(str(mid))
        except Exception:
            pass

        # Fallback for Ollama native /api/tags endpoint.
        if not models and self.base_url.endswith("/v1"):
            root = self.base_url[:-3]
            try:
                if self._external_client is not None:
                    resp = self._external_client.get(f"{root}/api/tags")
                else:
                    with httpx.Client(timeout=5.0) as client:
                        resp = client.get(f"{root}/api/tags")
                if resp.status_code == 200:
                    for item in resp.json().get("models") or []:
                        name = item.get("name")
                        if name:
                            models.append(str(name))
            except Exception:
                pass

        return _filter_models_for_endpoint(self.base_url, sorted(set(models)))


_NON_CHAT_GEMINI_TOKENS = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "audio",
    "aqa",
    "learnlm",
    "antigravity-preview",
    "robotics",
    "computer-use",
)


def _filter_models_for_endpoint(base_url: str, models: list[str]) -> list[str]:
    if "generativelanguage.googleapis.com" not in (base_url or "").lower():
        return models
    filtered = [
        m for m in models
        if not any(tok in m.lower() for tok in _NON_CHAT_GEMINI_TOKENS)
    ]
    # Keep recommended free/paid chat + tool-calling models first.
    preferred = [
        m for m in filtered
        if any(p in m.lower() for p in ("gemini-3.5-flash-lite", "gemini-helium", "gemini-3.5-flash", "gemini-2.5-pro"))
    ]
    rest = [m for m in filtered if m not in preferred]
    return preferred + rest
