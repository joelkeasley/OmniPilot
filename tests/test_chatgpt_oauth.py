"""Tests for Sign in with ChatGPT OAuth PKCE client and Responses API adapter."""

import base64
import json
import os
import time
import urllib.parse
from pathlib import Path

import httpx

from omnipilot.config import AppConfig, ProviderConfig
from omnipilot.providers.base import ChatMessage, ImageAttachment, ToolCall
from omnipilot.providers.chatgpt_oauth import (
    DYNAMIC_CLIENT_ID,
    ChatGPTOAuthManager,
    ChatGPTOAuthState,
    build_authorize_url,
    make_pkce_pair,
)
from omnipilot.providers.openai_responses import OpenAIResponsesProvider, parse_responses_sse


def _fake_jwt(claims: dict) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{hdr}.{body}.sig"


def test_pkce_and_authorize_url_dynamic_vs_registered() -> None:
    verifier, challenge = make_pkce_pair()
    assert len(verifier) >= 43
    assert "=" not in challenge

    st = ChatGPTOAuthState()
    assert st.ext_agent_host_id.startswith("urn:uuid:")
    url1 = build_authorize_url(st, "http://127.0.0.1:51234/auth/callback", challenge, "st1", "n1")
    qs1 = urllib.parse.parse_qs(urllib.parse.urlparse(url1).query)
    assert qs1["client_id"] == [DYNAMIC_CLIENT_ID]
    assert qs1["agent_name_hint"] == ["OmniPilot"]
    assert qs1["ext_agent_host_id"] == [st.ext_agent_host_id]
    assert "chatgpt.tokens.use.direct" in qs1["scope"][0]
    assert qs1["resource"] == ["https://api.openai.com/v1"]

    # After dynamic registration issues an oaiapp_ client_id, omit agent_name_hint & ext_agent_host_id.
    st.client_id = "oaiapp_test123"
    url2 = build_authorize_url(st, "http://127.0.0.1:51234/auth/callback", challenge, "st2", "n2")
    qs2 = urllib.parse.parse_qs(urllib.parse.urlparse(url2).query)
    assert qs2["client_id"] == ["oaiapp_test123"]
    assert "agent_name_hint" not in qs2
    assert "ext_agent_host_id" not in qs2


def test_oauth_refresh_rotation_and_signout(tmp_path: Path) -> None:
    token_path = tmp_path / "oauth.json"
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.content.decode())
        return httpx.Response(
            200,
            json={
                "access_token": "acc_new",
                "refresh_token": "ref_new",
                "expires_in": 3600,
                "client_id": "oaiapp_saved",
                "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
                "id_token": _fake_jwt({"email": "user@example.com"}),
            },
        )

    mgr = ChatGPTOAuthManager(path=token_path, client=httpx.Client(transport=httpx.MockTransport(handler)))
    mgr._state.client_id = "oaiapp_saved"
    mgr._state.refresh_token = "ref_old"
    mgr._state.access_token = "acc_old"
    mgr._state.expires_at = time.time() - 10
    host_id = mgr._state.ext_agent_host_id
    mgr._save()

    tok = mgr.get_valid_access_token()
    assert tok == "acc_new"
    assert len(calls) == 1
    assert "grant_type=refresh_token" in calls[0]
    assert mgr.status() == (True, "Signed in as user@example.com")

    mgr.sign_out()
    assert mgr.status()[0] is False
    # Persistent host_id and issued client_id survive sign-out for clean re-auth.
    reloaded = mgr.reload()
    assert reloaded.ext_agent_host_id == host_id
    assert reloaded.client_id == "oaiapp_saved"


def test_parse_responses_sse_text_and_tool_call() -> None:
    sse = [
        'event: response.output_text.delta',
        'data: {"type":"response.output_text.delta","delta":"Hello "}',
        '',
        'event: response.output_text.delta',
        'data: {"type":"response.output_text.delta","delta":"world!"}',
        '',
        'event: response.output_item.done',
        'data: {"type":"response.output_item.done","item":{"type":"function_call","call_id":"call_42","name":"launch_app","arguments":"{\\"app_name\\":\\"notepad\\"}"}}',
        '',
        'event: response.completed',
        'data: {"type":"response.completed","response":{"status":"completed","output":[{"type":"function_call","call_id":"call_42","name":"launch_app","arguments":"{\\"app_name\\":\\"notepad\\"}"}]}}',
        '',
    ]
    resp = parse_responses_sse(sse)
    assert resp.content == "Hello world!"
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].id == "call_42"
    assert resp.tool_calls[0].name == "launch_app"
    assert resp.tool_calls[0].arguments == {"app_name": "notepad"}


def test_responses_provider_request_and_model_catalog(tmp_path: Path) -> None:
    oauth = ChatGPTOAuthManager(path=tmp_path / "oauth.json")
    oauth._state.access_token = "tok_test"
    oauth._state.expires_at = time.time() + 3600
    oauth._save()

    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer tok_test"
        if request.url.path == "/v1/responses":
            captured["body"] = json.loads(request.content.decode())
            sse = (
                'event: response.completed\n'
                'data: {"type":"response.completed","response":{"status":"completed","output":'
                '[{"type":"message","content":[{"type":"output_text","text":"All set."}]}]}}\n\n'
            )
            return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"slug": "gpt-5", "visibility": "list"},
                        {"slug": "internal-hidden", "visibility": "hide"},
                        {"slug": "gpt-4o", "visibility": "list"},
                    ]
                },
            )
        return httpx.Response(404)

    cfg = ProviderConfig(
        name="ChatGPT (Plus / Pro Sign-In)",
        kind="chatgpt_oauth",
        base_url="https://api.openai.com/v1",
        model="gpt-4o",
        supports_vision=True,
        supports_tools=True,
    )
    provider = OpenAIResponsesProvider(cfg, oauth=oauth, client=httpx.Client(transport=httpx.MockTransport(handler)))

    resp = provider.chat(
        [
            ChatMessage(role="system", content="You are OmniPilot."),
            ChatMessage(role="user", content="See this", images=[ImageAttachment("image/jpeg", "YWJj")]),
            ChatMessage(role="assistant", tool_calls=[ToolCall(id="c1", name="list_windows", arguments={})]),
            ChatMessage(role="tool", tool_call_id="c1", tool_name="list_windows", content='{"ok": true}'),
        ],
        tools=[{"type": "function", "function": {"name": "list_windows", "description": "List", "parameters": {"type": "object"}}}],
    )
    assert resp.content == "All set."
    body = captured["body"]
    assert body["store"] is False
    assert body["stream"] is True
    assert body["instructions"] == "You are OmniPilot."
    assert body["tools"][0]["name"] == "list_windows"
    assert body["input"][0]["content"][1]["type"] == "input_image"
    assert body["input"][2]["type"] == "function_call_output"

    models = provider.list_models()
    assert models == ["gpt-4o", "gpt-5"]


def test_existing_config_gets_chatgpt_oauth_preset_and_settings_ui(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    old = {
        "active_provider": "LM Studio",
        "providers": {
            "LM Studio": {
                "name": "LM Studio",
                "kind": "openai_compat",
                "base_url": "http://localhost:1234/v1",
                "model": "local-model",
            }
        },
    }
    cfg = AppConfig.from_dict(old)
    assert cfg.active_provider == "LM Studio"
    assert "ChatGPT (Plus / Pro Sign-In)" in cfg.providers
    assert cfg.providers["ChatGPT (Plus / Pro Sign-In)"].kind == "chatgpt_oauth"

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    _ = app
    dlg = SettingsDialog(cfg)
    dlg._on_provider_selected("ChatGPT (Plus / Pro Sign-In)")
    assert not dlg.oauth_panel.isHidden()
    assert dlg.p_api_key.isHidden()
    assert "Free ChatGPT accounts" in dlg.provider_note_label.text()

    assert "Google Gemini (AI Studio)" in cfg.providers
    assert cfg.providers["Google Gemini (AI Studio)"].api_key_env == "GEMINI_API_KEY"
    dlg._on_provider_selected("Google Gemini (AI Studio)")
    assert "Antigravity" in dlg.provider_note_label.text()
    assert dlg.oauth_panel.isHidden()
    assert not dlg.p_api_key.isHidden()

    cfg.providers["Anthropic (Claude)"] = ProviderConfig(
        name="Anthropic (Claude)",
        kind="anthropic",
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet-latest",
    )
    dlg._config = cfg
    dlg._on_provider_selected("Anthropic (Claude)")
    assert "Max ($100/mo)" in dlg.provider_note_label.text()
    dlg.close()
