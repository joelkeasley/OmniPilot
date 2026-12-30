"""Configuration management for OmniPilot, persisted as JSON in %APPDATA%."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


def default_config_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "OmniPilot"
    return Path.home() / ".omnipilot"


def default_config_path() -> Path:
    return default_config_dir() / "config.json"


@dataclass
class ProviderConfig:
    """Configuration for a single LLM provider profile."""

    name: str
    kind: str  # "openai_compat" | "anthropic"
    base_url: str
    model: str
    api_key: str = ""
    api_key_env: str = ""
    supports_vision: bool = True
    supports_tools: bool = True
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout_seconds: float = 120.0

    def resolved_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            return os.environ.get(self.api_key_env, "")
        return ""


@dataclass
class MCPServerConfig:
    """Configuration for an external stdio MCP server."""

    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    enabled: bool = True


@dataclass
class HotkeyConfig:
    toggle_popup: str = "Ctrl+Space"
    toggle_voice: str = "Ctrl+Shift+Space"
    screenshot_chat: str = "Ctrl+Shift+S"


@dataclass
class VoiceConfig:
    enabled: bool = True
    whisper_model: str = "base.en"  # tiny.en, base.en, small.en, medium.en, large-v3-turbo
    whisper_device: str = "cpu"  # cpu | auto | cuda (cpu avoids missing cuBLAS DLL errors)
    whisper_compute_type: str = "int8"
    language: str = "en"
    input_device: str = ""  # Empty = system default mic; otherwise device name substring
    vad_filter: bool = False  # Off by default so quiet opening words are never clipped
    sample_rate: int = 16000
    max_record_seconds: int = 30
    tts_enabled: bool = False
    tts_engine: str = "edge_neural"  # "edge_neural" | "sapi"
    tts_voice: str = "en-US-AndrewNeural"
    tts_rate: int = 185
    tts_volume: float = 0.9
    tts_max_chars: int = 2000


@dataclass
class SafetyConfig:
    # "always_ask" | "confirm_risky" | "auto_low_medium" | "trust_all"
    mode: str = "confirm_risky"
    blocked_commands: list[str] = field(
        default_factory=lambda: [
            "format ",
            "diskpart",
            "bcdedit",
            "cipher /w",
            "remove-item -recurse -force c:\\",
            "rd /s /q c:\\",
            "del /s /q c:\\",
        ]
    )
    audit_log_enabled: bool = True
    max_agent_steps: int = 20


@dataclass
class TeamConfig:
    """Multi-model role routing for splitting complex tasks across providers."""

    enabled: bool = False
    planner_provider: str = ""  # Empty = use active provider
    executor_provider: str = ""  # Empty = use active provider
    vision_provider: str = ""  # Empty = use active provider
    max_subtasks: int = 6
    verify_result: bool = True


@dataclass
class AppConfig:
    active_provider: str = "Ollama"
    providers: dict[str, ProviderConfig] = field(default_factory=dict)
    hotkeys: HotkeyConfig = field(default_factory=HotkeyConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    team: TeamConfig = field(default_factory=TeamConfig)
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)
    include_screen_context: bool = False
    background_mode: bool = False
    auto_check_updates: bool = True
    start_minimized: bool = False
    browser_headless: bool = False
    popup_x: int | None = None
    popup_y: int | None = None
    popup_width: int | None = None
    popup_height: int | None = None

    def __post_init__(self) -> None:
        if not self.providers:
            self.providers = default_providers()
        if self.active_provider not in self.providers:
            self.active_provider = next(iter(self.providers))

    def current_provider(self) -> ProviderConfig:
        if self.active_provider in self.providers:
            return self.providers[self.active_provider]
        return next(iter(self.providers.values()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_provider": self.active_provider,
            "providers": {k: asdict(v) for k, v in self.providers.items()},
            "hotkeys": asdict(self.hotkeys),
            "voice": asdict(self.voice),
            "safety": asdict(self.safety),
            "team": asdict(self.team),
            "mcp_servers": [asdict(s) for s in self.mcp_servers],
            "include_screen_context": self.include_screen_context,
            "background_mode": self.background_mode,
            "auto_check_updates": self.auto_check_updates,
            "start_minimized": self.start_minimized,
            "browser_headless": self.browser_headless,
            "popup_x": self.popup_x,
            "popup_y": self.popup_y,
            "popup_width": self.popup_width,
            "popup_height": self.popup_height,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        providers_raw = data.get("providers") or {}
        providers = {
            name: ProviderConfig(**cfg)
            for name, cfg in providers_raw.items()
            if isinstance(cfg, dict)
        }
        # Ensure newly added built-in presets (like ChatGPT Plus/Pro Sign-In) appear for existing configs.
        if providers:
            for preset_name, preset_cfg in default_providers().items():
                if preset_name not in providers:
                    providers[preset_name] = preset_cfg
        hotkeys = HotkeyConfig(**(data.get("hotkeys") or {}))
        voice = VoiceConfig(**(data.get("voice") or {}))
        safety = SafetyConfig(**(data.get("safety") or {}))
        team = TeamConfig(**(data.get("team") or {}))
        mcp_servers = [
            MCPServerConfig(**srv)
            for srv in (data.get("mcp_servers") or [])
            if isinstance(srv, dict)
        ]
        return cls(
            active_provider=data.get("active_provider", "Ollama"),
            providers=providers or default_providers(),
            hotkeys=hotkeys,
            voice=voice,
            safety=safety,
            team=team,
            mcp_servers=mcp_servers,
            include_screen_context=bool(data.get("include_screen_context", False)),
            background_mode=bool(data.get("background_mode", False)),
            auto_check_updates=bool(data.get("auto_check_updates", True)),
            start_minimized=bool(data.get("start_minimized", False)),
            browser_headless=bool(data.get("browser_headless", False)),
            popup_x=data.get("popup_x"),
            popup_y=data.get("popup_y"),
            popup_width=data.get("popup_width"),
            popup_height=data.get("popup_height"),
        )


def default_providers() -> dict[str, ProviderConfig]:
    """Sensible presets for the most popular local and cloud AI backends."""
    return {
        "Ollama": ProviderConfig(
            name="Ollama",
            kind="openai_compat",
            base_url="http://localhost:11434/v1",
            model="llama3.2",
            api_key="ollama",
            supports_vision=False,
            supports_tools=True,
        ),
        "LM Studio": ProviderConfig(
            name="LM Studio",
            kind="openai_compat",
            base_url="http://localhost:1234/v1",
            model="local-model",
            api_key="lm-studio",
            supports_vision=False,
            supports_tools=True,
        ),
        "ChatGPT (Plus / Pro Sign-In)": ProviderConfig(
            name="ChatGPT (Plus / Pro Sign-In)",
            kind="chatgpt_oauth",
            base_url="https://api.openai.com/v1",
            model="gpt-4o",
            api_key="",
            supports_vision=True,
            supports_tools=True,
        ),
        "OpenAI (ChatGPT)": ProviderConfig(
            name="OpenAI (ChatGPT)",
            kind="openai_compat",
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            api_key_env="OPENAI_API_KEY",
            supports_vision=True,
            supports_tools=True,
        ),
        "Google Gemini (AI Studio)": ProviderConfig(
            name="Google Gemini (AI Studio)",
            kind="openai_compat",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model="gemini-3.5-flash-lite",
            api_key_env="GEMINI_API_KEY",
            supports_vision=True,
            supports_tools=True,
        ),
        "Perplexity": ProviderConfig(
            name="Perplexity",
            kind="openai_compat",
            base_url="https://api.perplexity.ai/orchestrator/v1",
            model="perplexity/glm-5.3",
            api_key_env="PERPLEXITY_API_KEY",
            supports_vision=True,
            supports_tools=True,
        ),
        "OpenRouter": ProviderConfig(
            name="OpenRouter",
            kind="openai_compat",
            base_url="https://openrouter.ai/api/v1",
            model="openai/gpt-4o-mini",
            api_key_env="OPENROUTER_API_KEY",
            supports_vision=True,
            supports_tools=True,
        ),
        "Anthropic (Claude)": ProviderConfig(
            name="Anthropic (Claude)",
            kind="anthropic",
            base_url="https://api.anthropic.com",
            model="claude-3-5-sonnet-latest",
            api_key_env="ANTHROPIC_API_KEY",
            supports_vision=True,
            supports_tools=True,
        ),
        "Custom OpenAI-Compatible": ProviderConfig(
            name="Custom OpenAI-Compatible",
            kind="openai_compat",
            base_url="http://localhost:8000/v1",
            model="default",
            api_key="",
            supports_vision=False,
            supports_tools=True,
        ),
    }


def provider_tier_note(name: str, kind: str) -> str:
    """Concise, accurate auth & plan-tier guidance displayed in Settings → AI Providers."""
    notes = {
        "Ollama": "Local & free — runs offline via Ollama on your PC (no API key or paid plan needed).",
        "LM Studio": "Local & free — start LM Studio's local server on port 1234 and click Refresh to load your model.",
        "ChatGPT (Plus / Pro Sign-In)": (
            "Plan OAuth: Eligible paid plans only (Plus, Pro, Business). "
            "Free ChatGPT accounts do not include third-party plan-usage sharing (chatgpt.tokens.use.direct)."
        ),
        "OpenAI (ChatGPT)": (
            "API key only: Uses separate pay-as-you-go API billing at platform.openai.com. "
            "ChatGPT Plus/Pro web subscriptions do not include API credits."
        ),
        "Anthropic (Claude)": (
            "API key only: Consumer OAuth (Free/Pro/Max/Ultra) is prohibited in third-party apps. "
            "Pro includes no API credits; Max ($100/mo) and Ultra ($200/mo) include monthly Platform API credits via Claude Console."
        ),
        "Google Gemini (AI Studio)": (
            "API key only (GEMINI_API_KEY from aistudio.google.com). "
            "Free-tier keys cover models like gemini-3.5-flash-lite / gemini-helium (prompts may be used for product improvement); "
            "Pro models require Google Cloud Billing linked in AI Studio (consumer Google AI Pro/Ultra plans are separate from API billing). "
            "Antigravity OAuth tokens cannot be reused or proxied in third-party apps (ToS §6)."
        ),
        "Perplexity": (
            "API key only (PERPLEXITY_API_KEY from the Perplexity API Console). "
            "Uses Perplexity's OpenAI-compatible Orchestrator API (/orchestrator/v1); click Refresh to browse all models. "
            "Consumer Perplexity Pro / Max subscriptions do not include API credits — prepaid API billing is separate."
        ),
        "OpenRouter": "API key only: Pay-as-you-go access to 100+ cloud models (includes some free models).",
        "Custom OpenAI-Compatible": "Any OpenAI /v1/chat/completions-compatible server (vLLM, Groq, llama.cpp, Together, etc.).",
    }
    if name in notes:
        return notes[name]
    if kind == "chatgpt_oauth":
        return notes["ChatGPT (Plus / Pro Sign-In)"]
    if kind == "anthropic":
        return notes["Anthropic (Claude)"]
    return "Standard OpenAI-compatible API endpoint."


def load_config(path: Path | None = None) -> AppConfig:
    target = path or default_config_path()
    if not target.exists():
        cfg = AppConfig()
        save_config(cfg, target)
        return cfg
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return AppConfig()
        return AppConfig.from_dict(raw)
    except Exception:
        return AppConfig()


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    target = path or default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(config.to_dict(), indent=2), encoding="utf-8")
    return target
