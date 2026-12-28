"""Tests for config persistence and safety policy evaluation."""

from pathlib import Path

from omnipilot.config import AppConfig, load_config, save_config
from omnipilot.safety import RiskLevel, SafetyGuard


def test_config_roundtrip_and_presets(tmp_path: Path) -> None:
    cfg = AppConfig()
    assert "Ollama" in cfg.providers
    assert "LM Studio" in cfg.providers
    assert "OpenAI (ChatGPT)" in cfg.providers
    assert "Anthropic (Claude)" in cfg.providers

    cfg.active_provider = "LM Studio"
    cfg.hotkeys.toggle_popup = "Alt+Space"
    cfg_path = tmp_path / "config.json"
    save_config(cfg, cfg_path)

    loaded = load_config(cfg_path)
    assert loaded.active_provider == "LM Studio"
    assert loaded.hotkeys.toggle_popup == "Alt+Space"
    assert loaded.current_provider().base_url == "http://localhost:1234/v1"


def test_safety_modes_and_hard_blocks(tmp_path: Path) -> None:
    cfg = AppConfig().safety
    guard = SafetyGuard(cfg, audit_path=tmp_path / "audit.jsonl")

    # Default mode confirm_risky
    assert not guard.evaluate("list_windows", {}, RiskLevel.LOW).needs_confirmation
    assert guard.evaluate("write_text_file", {"path": "a.txt"}, RiskLevel.MEDIUM).needs_confirmation
    assert guard.evaluate("run_powershell", {"command": "Get-Date"}, RiskLevel.HIGH).needs_confirmation

    # Hard-blocked even in trust_all mode
    cfg.mode = "trust_all"
    blocked = guard.evaluate("run_powershell", {"command": "format c:"}, RiskLevel.HIGH)
    assert not blocked.allowed

    # Audit log written
    guard.log_action("list_windows", {}, RiskLevel.LOW, "ok", "3 windows")
    assert (tmp_path / "audit.jsonl").exists()
