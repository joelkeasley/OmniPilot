"""Lightweight local & cloud AI availability detector for Settings → AI Providers.

Checks only standard executable/install paths, localhost health endpoints, and whether
API keys/OAuth state exist (never prints secret keys and never reads third-party OAuth tokens).
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from omnipilot.config import AppConfig, ProviderConfig
from omnipilot.providers.chatgpt_oauth import ChatGPTOAuthManager


@dataclass
class ProviderStatus:
    name: str
    # "ready" (running/signed-in/key set) | "installed" (binary present, not running) | "missing"
    state: str
    detail: str


def _is_installed_ollama() -> bool:
    if shutil.which("ollama"):
        return True
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        if local and (Path(local) / "Programs" / "Ollama" / "ollama.exe").exists():
            return True
    return False


def _is_installed_lmstudio() -> bool:
    home = Path.home()
    if (home / ".lmstudio").exists():
        return True
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            for rel in (
                Path("Programs") / "LM Studio" / "LM Studio.exe",
                Path("LM Studio") / "LM Studio.exe",
            ):
                if (Path(local) / rel).exists():
                    return True
    return False


def _is_installed_jan() -> bool:
    if shutil.which("jan"):
        return True
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        if local and (Path(local) / "Programs" / "Jan" / "Jan.exe").exists():
            return True
    return False


def _is_installed_antigravity() -> bool:
    if shutil.which("agy"):
        return True
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            for rel in (
                Path("Programs") / "Antigravity" / "Antigravity.exe",
                Path("Antigravity") / "Antigravity.exe",
            ):
                if (Path(local) / rel).exists():
                    return True
    return False


def _is_installed_claude_desktop() -> bool:
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        if local and (Path(local) / "AnthropicClaude" / "claude.exe").exists():
            return True
    return False


def _probe_models_endpoint(url: str, headers: dict[str, str] | None = None, client: httpx.Client | None = None) -> tuple[bool, int]:
    try:
        if client is not None:
            resp = client.get(url, headers=headers or {})
        else:
            with httpx.Client(timeout=0.8) as c:
                resp = c.get(url, headers=headers or {})
        if resp.status_code != 200:
            return False, 0
        payload = resp.json()
        items = payload.get("models") or payload.get("data") or []
        return True, len(items) if isinstance(items, list) else 0
    except Exception:
        return False, 0


def _is_localhost_url(url: str) -> bool:
    lowered = (url or "").lower()
    return "://localhost" in lowered or "://127.0.0.1" in lowered or "://[::1]" in lowered


def detect_provider_status(
    cfg: ProviderConfig,
    oauth: ChatGPTOAuthManager | None = None,
    client: httpx.Client | None = None,
) -> ProviderStatus:
    """Detect whether a single provider preset is ready, installed, or not configured."""
    if cfg.kind == "chatgpt_oauth":
        mgr = oauth or ChatGPTOAuthManager()
        signed_in, detail = mgr.status()
        return ProviderStatus(cfg.name, "ready" if signed_in else "missing", detail)

    base = cfg.base_url.rstrip("/")
    if cfg.name == "Ollama" or ("11434" in base and _is_localhost_url(base)):
        root = base[:-3] if base.endswith("/v1") else base
        ok, count = _probe_models_endpoint(f"{root}/api/tags", client=client)
        if ok:
            label = f"Running ({count} model{'s' if count != 1 else ''})"
            return ProviderStatus(cfg.name, "ready", label)
        if _is_installed_ollama():
            return ProviderStatus(cfg.name, "installed", "Installed (not running)")
        return ProviderStatus(cfg.name, "missing", "Not detected")

    if cfg.name == "LM Studio" or ("1234" in base and _is_localhost_url(base)):
        ok, count = _probe_models_endpoint(f"{base}/models", client=client)
        if ok:
            label = f"Running ({count} model{'s' if count != 1 else ''} loaded)"
            return ProviderStatus(cfg.name, "ready", label)
        if _is_installed_lmstudio():
            return ProviderStatus(cfg.name, "installed", "Installed (server off)")
        return ProviderStatus(cfg.name, "missing", "Not detected")

    if _is_localhost_url(base):
        ok, count = _probe_models_endpoint(f"{base}/models", client=client)
        if ok:
            return ProviderStatus(cfg.name, "ready", f"Reachable ({count} model{'s' if count != 1 else ''})")
        return ProviderStatus(cfg.name, "missing", "Local server not reachable")

    # Cloud API-key provider (OpenAI, Gemini, Anthropic, OpenRouter, etc.)
    if cfg.resolved_api_key():
        source = "key saved" if cfg.api_key else f"env {cfg.api_key_env}"
        return ProviderStatus(cfg.name, "ready", f"API key configured ({source})")
    env_hint = f" (set {cfg.api_key_env} or paste key)" if cfg.api_key_env else ""
    return ProviderStatus(cfg.name, "missing", f"No API key{env_hint}")


def detect_companion_apps() -> list[str]:
    """Detect installed desktop AI apps on this PC (path/PATH checks only — no token reading)."""
    found: list[str] = []
    checks: list[tuple[str, Any]] = [
        ("Ollama", _is_installed_ollama),
        ("LM Studio", _is_installed_lmstudio),
        ("Jan", _is_installed_jan),
        ("Claude Desktop (use API key)", _is_installed_claude_desktop),
        ("Antigravity (use Gemini API key)", _is_installed_antigravity),
    ]
    for label, fn in checks:
        try:
            if fn():
                found.append(label)
        except Exception:
            continue
    return found


def detect_all_providers(
    config: AppConfig,
    oauth: ChatGPTOAuthManager | None = None,
) -> tuple[dict[str, ProviderStatus], list[str]]:
    mgr = oauth or ChatGPTOAuthManager()
    statuses = {name: detect_provider_status(cfg, oauth=mgr) for name, cfg in config.providers.items()}
    companions = detect_companion_apps()
    return statuses, companions
