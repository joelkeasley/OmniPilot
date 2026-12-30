"""OpenAI 'Sign in with ChatGPT' OAuth 2.0 + PKCE client with Dynamic Client Registration.

Allows open-source/local desktop apps to authenticate a user's ChatGPT Plus/Pro subscription
via browser OAuth and run inference against their plan quota instead of separate API credits.

Tokens are stored locally in %APPDATA%/OmniPilot/chatgpt_oauth.json and refreshed automatically.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import secrets
import threading
import time
import urllib.parse
import uuid
import webbrowser
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx

from omnipilot.config import default_config_dir

AUTH_ENDPOINT = "https://auth.openai.com/api/accounts/authorize"
TOKEN_ENDPOINT = "https://auth.openai.com/api/accounts/oauth/token"
RESOURCE_URL = "https://api.openai.com/v1"
DYNAMIC_CLIENT_ID = "dynamic_agent_client"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


def default_oauth_path() -> Path:
    return default_config_dir() / "chatgpt_oauth.json"


def make_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _decode_jwt_claims(jwt_token: str) -> dict[str, Any]:
    """Decode unverified JWT payload strictly for human-readable display (email/name)."""
    parts = (jwt_token or "").split(".")
    if len(parts) < 2:
        return {}
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8"))
    except Exception:
        return {}


@dataclass
class ChatGPTOAuthState:
    ext_agent_host_id: str = ""
    client_id: str = DYNAMIC_CLIENT_ID
    access_token: str = ""
    refresh_token: str = ""
    expires_at: float = 0.0
    account_label: str = ""
    granted_scopes: str = ""

    def __post_init__(self) -> None:
        if not self.ext_agent_host_id:
            self.ext_agent_host_id = f"urn:uuid:{uuid.uuid4()}"
        if not self.client_id:
            self.client_id = DYNAMIC_CLIENT_ID

    @property
    def is_signed_in(self) -> bool:
        return bool(self.access_token or self.refresh_token)

    @property
    def has_plan_usage_scope(self) -> bool:
        if not self.granted_scopes:
            return True  # Some token responses omit echoed scope; let API enforce
        return "chatgpt.tokens.use.direct" in self.granted_scopes.split()

    def is_expired(self, skew_seconds: float = 60.0) -> bool:
        return not self.access_token or time.time() >= (self.expires_at - skew_seconds)


class ChatGPTOAuthError(RuntimeError):
    """Raised when ChatGPT OAuth sign-in or token refresh fails."""


def build_authorize_url(
    state: ChatGPTOAuthState,
    redirect_uri: str,
    code_challenge: str,
    csrf_state: str,
    nonce: str,
    agent_name: str = "OmniPilot",
) -> str:
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": state.client_id,
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "resource": RESOURCE_URL,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": csrf_state,
        "nonce": nonce,
    }
    if state.client_id == DYNAMIC_CLIENT_ID:
        params["agent_name_hint"] = agent_name
        params["ext_agent_host_id"] = state.ext_agent_host_id
    return f"{AUTH_ENDPOINT}?{urllib.parse.urlencode(params)}"


class ChatGPTOAuthManager:
    """Manages browser PKCE sign-in, token storage, refresh rotation, and sign-out."""

    def __init__(self, path: Path | None = None, client: httpx.Client | None = None) -> None:
        self.path = path or default_oauth_path()
        self._external_client = client
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> ChatGPTOAuthState:
        try:
            if not self.path.exists():
                return ChatGPTOAuthState()
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return ChatGPTOAuthState()
            return ChatGPTOAuthState(**{k: v for k, v in raw.items() if k in ChatGPTOAuthState.__dataclass_fields__})
        except Exception:
            return ChatGPTOAuthState()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(asdict(self._state), indent=2), encoding="utf-8")

    def reload(self) -> ChatGPTOAuthState:
        with self._lock:
            self._state = self._load()
            return self._state

    def status(self) -> tuple[bool, str]:
        with self._lock:
            self._state = self._load()
            if not self._state.is_signed_in:
                return False, "Not signed in"
            label = self._state.account_label or "ChatGPT account"
            if not self._state.has_plan_usage_scope:
                return True, f"Signed in as {label} (warning: plan-usage scope not granted)"
            return True, f"Signed in as {label}"

    def sign_out(self) -> None:
        """Clear tokens while keeping ext_agent_host_id and issued client_id for clean re-auth."""
        with self._lock:
            self._state.access_token = ""
            self._state.refresh_token = ""
            self._state.expires_at = 0.0
            self._state.account_label = ""
            self._state.granted_scopes = ""
            self._save()

    def _apply_token_response(self, data: dict[str, Any], callback_client_id: str = "") -> None:
        access = str(data.get("access_token") or "")
        if not access:
            raise ChatGPTOAuthError(f"Token response missing access_token: {str(data)[:240]}")
        self._state.access_token = access
        new_refresh = data.get("refresh_token")
        if new_refresh:
            self._state.refresh_token = str(new_refresh)
        expires_in = float(data.get("expires_in") or 3600)
        self._state.expires_at = time.time() + expires_in
        if data.get("client_id"):
            self._state.client_id = str(data["client_id"])
        elif callback_client_id and callback_client_id != DYNAMIC_CLIENT_ID:
            self._state.client_id = callback_client_id
        if data.get("scope"):
            self._state.granted_scopes = str(data["scope"])
        id_token = str(data.get("id_token") or "")
        if id_token:
            claims = _decode_jwt_claims(id_token)
            label = claims.get("email") or claims.get("name") or claims.get("preferred_username") or ""
            if label:
                self._state.account_label = str(label)
        self._save()

    def _post_token(self, form_data: dict[str, str]) -> dict[str, Any]:
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        try:
            if self._external_client is not None:
                resp = self._external_client.post(TOKEN_ENDPOINT, headers=headers, data=form_data)
            else:
                with httpx.Client(timeout=20.0) as client:
                    resp = client.post(TOKEN_ENDPOINT, headers=headers, data=form_data)
        except httpx.HTTPError as exc:
            raise ChatGPTOAuthError(f"Could not reach OpenAI token endpoint: {exc}") from exc

        if resp.status_code >= 400:
            body_preview = resp.text[:400]
            hint = ""
            if "invalid_grant" in body_preview:
                hint = (
                    "\n\nNote: If you are using a Free ChatGPT account, OpenAI restricts third-party "
                    "plan-usage sharing (chatgpt.tokens.use.direct) to eligible paid plans (Plus, Pro, Business). "
                    "Try a paid account or use an OpenAI API key instead."
                )
            raise ChatGPTOAuthError(
                f"OpenAI OAuth token request failed (HTTP {resp.status_code}): {body_preview}{hint}"
            )
        return resp.json()

    def refresh_tokens(self) -> str:
        with self._lock:
            self._state = self._load()
            if not self._state.refresh_token:
                raise ChatGPTOAuthError("Not signed in to ChatGPT. Open Settings → AI Providers and sign in.")
            form = {
                "grant_type": "refresh_token",
                "client_id": self._state.client_id,
                "refresh_token": self._state.refresh_token,
                "resource": RESOURCE_URL,
            }
            data = self._post_token(form)
            self._apply_token_response(data)
            return self._state.access_token

    def get_valid_access_token(self) -> str:
        with self._lock:
            self._state = self._load()
            if not self._state.is_signed_in:
                raise ChatGPTOAuthError(
                    "Not signed in to ChatGPT. Open Settings → AI Providers → ChatGPT (Plus / Pro Sign-In) and click Sign in."
                )
            if not self._state.is_expired():
                return self._state.access_token
        return self.refresh_tokens()

    def sign_in_interactive(self, timeout_seconds: float = 180.0, open_browser: bool = True) -> str:
        """Run loopback OAuth 2.0 + PKCE browser sign-in and return the account display label."""
        with self._lock:
            self._state = self._load()
            # Ensure ext_agent_host_id is persisted before starting dynamic registration.
            self._save()

        verifier, challenge = make_pkce_pair()
        csrf_state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        result: dict[str, str] = {}
        done = threading.Event()

        class _CallbackHandler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/auth/callback":
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("error"):
                    err = qs.get("error", ["unknown"])[0]
                    desc = qs.get("error_description", [""])[0]
                    result["error"] = f"{err}: {desc}".strip(": ")
                    msg = f"<h2>Sign-in failed</h2><p>{html.escape(result['error'])}</p><p>You can close this tab.</p>"
                elif qs.get("state", [""])[0] != csrf_state:
                    result["error"] = "OAuth state mismatch (possible CSRF)."
                    msg = "<h2>Sign-in failed</h2><p>State mismatch. Please retry from OmniPilot.</p>"
                else:
                    result["code"] = qs.get("code", [""])[0]
                    result["client_id"] = qs.get("client_id", [""])[0]
                    result["scope"] = qs.get("scope", [""])[0]
                    msg = (
                        "<h2>Authorization received</h2>"
                        "<p>Finishing sign-in in OmniPilot — check the OmniPilot window for status. "
                        "You can close this browser tab.</p>"
                    )
                body = (
                    "<!doctype html><html><body style='font-family:Segoe UI,sans-serif;"
                    "background:#161822;color:#E8ECF4;padding:40px;text-align:center'>"
                    f"{msg}</body></html>"
                ).encode("utf-8")
                self.send_response(200 if "code" in result else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                done.set()

        server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}/auth/callback"
        serve_thread = threading.Thread(target=server.serve_forever, daemon=True, name="omnipilot-oauth-cb")
        serve_thread.start()

        try:
            with self._lock:
                auth_url = build_authorize_url(
                    self._state,
                    redirect_uri=redirect_uri,
                    code_challenge=challenge,
                    csrf_state=csrf_state,
                    nonce=nonce,
                )
            if open_browser:
                webbrowser.open(auth_url)

            if not done.wait(timeout=timeout_seconds):
                raise ChatGPTOAuthError("Timed out waiting for ChatGPT browser sign-in.")
            if result.get("error"):
                raise ChatGPTOAuthError(result["error"])
            code = result.get("code", "")
            if not code:
                raise ChatGPTOAuthError("Authorization callback did not include a code.")

            callback_client_id = result.get("client_id", "")
            with self._lock:
                exchange_client_id = (
                    callback_client_id
                    if callback_client_id and callback_client_id != DYNAMIC_CLIENT_ID
                    else self._state.client_id
                )

            token_data = self._post_token(
                {
                    "grant_type": "authorization_code",
                    "client_id": exchange_client_id,
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                    "resource": RESOURCE_URL,
                }
            )
            with self._lock:
                if result.get("scope") and "scope" not in token_data:
                    token_data["scope"] = result["scope"]
                self._apply_token_response(token_data, callback_client_id=callback_client_id)
                if not self._state.has_plan_usage_scope:
                    raise ChatGPTOAuthError(
                        "Signed in, but OpenAI did not grant the 'chatgpt.tokens.use.direct' plan-usage scope. "
                        "Make sure you allow 'Use your ChatGPT plan' on the consent screen."
                    )
                return self._state.account_label or "ChatGPT account"
        finally:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
