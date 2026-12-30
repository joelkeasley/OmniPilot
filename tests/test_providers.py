"""Tests for OpenAI-compatible and Anthropic provider adapters."""

import json

import httpx

from omnipilot.config import ProviderConfig
from omnipilot.providers.anthropic_provider import AnthropicProvider
from omnipilot.providers.base import ChatMessage, ImageAttachment, ToolCall
from omnipilot.providers.openai_compat import OpenAICompatProvider


def test_openai_compat_chat_tool_call_and_vision() -> None:
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            captured["body"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "launch_app",
                                            "arguments": json.dumps({"app_name": "notepad"}),
                                        },
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2"}, {"name": "qwen2.5"}]})
        return httpx.Response(404)

    cfg = ProviderConfig(
        name="Ollama",
        kind="openai_compat",
        base_url="http://localhost:11434/v1",
        model="llama3.2",
        api_key="ollama",
        supports_vision=True,
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatProvider(cfg, client=client)

    resp = provider.chat(
        [ChatMessage(role="user", content="Open notepad", images=[ImageAttachment("image/jpeg", "YWJj")])],
        tools=[{"type": "function", "function": {"name": "launch_app", "parameters": {}}}],
    )
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "launch_app"
    assert resp.tool_calls[0].arguments == {"app_name": "notepad"}
    assert captured["body"]["messages"][0]["content"][1]["type"] == "image_url"

    # Fallback Ollama /api/tags discovery
    models = provider.list_models()
    assert models == ["llama3.2", "qwen2.5"]


def test_anthropic_provider_chat_and_tool_use() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        assert body["system"] == "Be concise."
        assert body["tools"][0]["name"] == "open_url"
        return httpx.Response(
            200,
            json={
                "stop_reason": "tool_use",
                "content": [
                    {"type": "text", "text": "Opening site."},
                    {
                        "type": "tool_use",
                        "id": "toolu_123",
                        "name": "open_url",
                        "input": {"url": "https://example.com"},
                    },
                ],
            },
        )

    cfg = ProviderConfig(
        name="Anthropic",
        kind="anthropic",
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet-latest",
        api_key="test-key",
        supports_vision=True,
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = AnthropicProvider(cfg, client=client)

    resp = provider.chat(
        [
            ChatMessage(role="system", content="Be concise."),
            ChatMessage(role="user", content="Open example.com"),
            ChatMessage(
                role="assistant",
                tool_calls=[ToolCall(id="toolu_0", name="open_url", arguments={"url": "https://a.test"})],
            ),
            ChatMessage(role="tool", tool_call_id="toolu_0", tool_name="open_url", content='{"ok": true}'),
        ],
        tools=[
            {
                "type": "function",
                "function": {"name": "open_url", "description": "Open URL", "parameters": {"type": "object"}},
            }
        ],
    )
    assert resp.content == "Opening site."
    assert resp.tool_calls[0].name == "open_url"
    assert resp.tool_calls[0].arguments == {"url": "https://example.com"}


def test_perplexity_preset_detection_and_tier_note(monkeypatch) -> None:
    from omnipilot.config import AppConfig, provider_tier_note
    from omnipilot.providers.detector import detect_provider_status

    cfg = AppConfig.from_dict({"active_provider": "Ollama", "providers": {}})
    assert "Perplexity" in cfg.providers
    pplx = cfg.providers["Perplexity"]
    assert pplx.kind == "openai_compat"
    assert pplx.base_url == "https://api.perplexity.ai/orchestrator/v1"
    assert pplx.api_key_env == "PERPLEXITY_API_KEY"
    assert "prepaid API billing" in provider_tier_note("Perplexity", "openai_compat")

    monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
    assert detect_provider_status(pplx).state == "missing"
    monkeypatch.setenv("PERPLEXITY_API_KEY", "pplx-test")
    st = detect_provider_status(pplx)
    assert st.state == "ready"
    assert "PERPLEXITY_API_KEY" in st.detail
