"""OpenAI Responses API (/v1/responses) adapter for ChatGPT Plus/Pro OAuth plan usage."""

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
from omnipilot.providers.chatgpt_oauth import ChatGPTOAuthError, ChatGPTOAuthManager


def _convert_tools(openai_tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Convert Chat Completions tool schemas to Responses API flat function tool format."""
    if not openai_tools:
        return []
    out: list[dict[str, Any]] = []
    for item in openai_tools:
        fn = item.get("function") or {}
        name = fn.get("name")
        if not name:
            continue
        out.append(
            {
                "type": "function",
                "name": name,
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
            }
        )
    return out


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            return {"_raw": raw}
    return {}


def _build_input_items(messages: list[ChatMessage], supports_vision: bool) -> tuple[str, list[dict[str, Any]]]:
    instructions_parts: list[str] = []
    items: list[dict[str, Any]] = []

    for msg in messages:
        if msg.role == "system":
            if msg.content:
                instructions_parts.append(msg.content)
            continue

        if msg.role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": msg.tool_call_id or "",
                    "output": msg.content or "",
                }
            )
            continue

        if msg.role == "assistant":
            if msg.content:
                items.append(
                    {
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": msg.content}],
                    }
                )
            for tc in msg.tool_calls:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tc.id,
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments),
                    }
                )
            continue

        # user message
        content: list[dict[str, Any]] = []
        if msg.content:
            content.append({"type": "input_text", "text": msg.content})
        if msg.images and supports_vision:
            for img in msg.images:
                content.append(
                    {
                        "type": "input_image",
                        "image_url": f"data:{img.mime_type};base64,{img.base64_data}",
                    }
                )
        items.append({"role": "user", "content": content or [{"type": "input_text", "text": ""}]})

    return "\n\n".join(instructions_parts), items


def parse_responses_sse(lines: list[str] | Any) -> LLMResponse:
    """Parse OpenAI Responses API Server-Sent Events into a normalized LLMResponse."""
    text_deltas: list[str] = []
    done_items: list[dict[str, Any]] = []
    completed_response: dict[str, Any] | None = None
    current_event = ""

    for raw_line in lines:
        line = raw_line.strip() if isinstance(raw_line, str) else raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            current_event = ""
            continue
        if line.startswith("event:"):
            current_event = line[6:].strip()
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str or data_str == "[DONE]":
            continue
        try:
            payload = json.loads(data_str)
        except json.JSONDecodeError:
            continue

        ev_type = payload.get("type") or current_event
        if ev_type == "response.output_text.delta":
            delta = payload.get("delta")
            if delta:
                text_deltas.append(str(delta))
        elif ev_type == "response.output_item.done":
            item = payload.get("item")
            if isinstance(item, dict):
                done_items.append(item)
        elif ev_type == "response.completed":
            resp_obj = payload.get("response")
            if isinstance(resp_obj, dict):
                completed_response = resp_obj
        elif ev_type in ("response.failed", "error"):
            err = payload.get("error") or (payload.get("response") or {}).get("error") or payload
            raise ProviderError(f"OpenAI Responses API error: {err}")

    # Prefer final completed output items if present, otherwise use streamed output_item.done items.
    output_items = (completed_response or {}).get("output") or done_items
    final_texts: list[str] = []
    tool_calls: list[ToolCall] = []
    seen_call_ids: set[str] = set()

    for item in output_items:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        if itype == "function_call":
            call_id = str(item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:8]}")
            if call_id in seen_call_ids:
                continue
            seen_call_ids.add(call_id)
            name = str(item.get("name") or "")
            if name:
                tool_calls.append(ToolCall(id=call_id, name=name, arguments=_parse_args(item.get("arguments"))))
        elif itype == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "output_text" and part.get("text"):
                    final_texts.append(str(part["text"]))

    content = "\n".join(final_texts).strip() if final_texts else "".join(text_deltas).strip()
    finish_reason = "tool_calls" if tool_calls else str((completed_response or {}).get("status") or "stop")
    return LLMResponse(content=content, tool_calls=tool_calls, finish_reason=finish_reason, raw=completed_response or {})


class OpenAIResponsesProvider(LLMProvider):
    """Calls OpenAI `/v1/responses` using a signed-in ChatGPT Plus/Pro OAuth token."""

    def __init__(
        self,
        config: ProviderConfig,
        oauth: ChatGPTOAuthManager | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self.base_url = config.base_url.rstrip("/")
        self.oauth = oauth or ChatGPTOAuthManager()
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

    def _bearer_token(self) -> str:
        # Allow explicit API key override if configured, otherwise use ChatGPT OAuth.
        api_key = self.config.resolved_api_key()
        if api_key:
            return api_key
        try:
            return self.oauth.get_valid_access_token()
        except ChatGPTOAuthError as exc:
            raise ProviderError(str(exc)) from exc

    def chat(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        token = self._bearer_token()
        instructions, input_items = _build_input_items(messages, self.config.supports_vision)
        body: dict[str, Any] = {
            "model": self.config.model,
            "input": input_items,
            "store": False,
            "stream": True,
        }
        if instructions:
            body["instructions"] = instructions
        if tools and self.config.supports_tools:
            body["tools"] = _convert_tools(tools)

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        url = f"{self.base_url}/responses"

        try:
            if self._external_client is not None:
                with self._external_client.stream("POST", url, headers=headers, json=body) as resp:
                    if resp.status_code >= 400:
                        detail = resp.read().decode("utf-8", errors="replace")[:500]
                        raise ProviderError(f"{self.config.name} returned HTTP {resp.status_code}: {detail}")
                    return parse_responses_sse(resp.iter_lines())

            client = httpx.Client(timeout=self.config.timeout_seconds)
            with self._client_lock:
                self._active_client = client
            try:
                with client.stream("POST", url, headers=headers, json=body) as resp:
                    if resp.status_code >= 400:
                        detail = resp.read().decode("utf-8", errors="replace")[:500]
                        raise ProviderError(f"{self.config.name} returned HTTP {resp.status_code}: {detail}")
                    return parse_responses_sse(resp.iter_lines())
            finally:
                with self._client_lock:
                    if self._active_client is client:
                        self._active_client = None
                client.close()
        except httpx.HTTPError as exc:
            raise ProviderError(f"Failed to reach {self.config.name} at {url}: {exc}") from exc

    def list_models(self) -> list[str]:
        try:
            token = self._bearer_token()
        except ProviderError:
            return []
        url = f"{self.base_url}/models"
        headers = {"Authorization": f"Bearer {token}"}
        try:
            if self._external_client is not None:
                resp = self._external_client.get(url, headers=headers)
            else:
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(url, headers=headers)
            if resp.status_code != 200:
                return []
            payload = resp.json()
            found: list[str] = []
            # ChatGPT plan token catalog returns {"models": [{"slug": "...", "visibility": "list"}]}
            for item in payload.get("models") or []:
                if isinstance(item, dict) and item.get("visibility", "list") == "list" and item.get("slug"):
                    found.append(str(item["slug"]))
            # Fallback for standard API shape {"data": [{"id": "..."}]}
            if not found:
                for item in payload.get("data") or []:
                    if isinstance(item, dict) and item.get("id"):
                        found.append(str(item["id"]))
            return sorted(set(found))
        except Exception:
            return []
