"""Tests for local & cloud AI provider detection and Settings UI status badges."""

import os
from pathlib import Path
from unittest.mock import patch

import httpx

from omnipilot.config import AppConfig, ProviderConfig
from omnipilot.providers.chatgpt_oauth import ChatGPTOAuthManager
from omnipilot.providers.detector import ProviderStatus, detect_provider_status


def test_detect_ollama_running_installed_and_missing() -> None:
    cfg = ProviderConfig(name="Ollama", kind="openai_compat", base_url="http://localhost:11434/v1", model="llama3.2")

    def running_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "llama3.2"}, {"name": "qwen2.5"}]})

    st = detect_provider_status(cfg, client=httpx.Client(transport=httpx.MockTransport(running_handler)))
    assert st.state == "ready"
    assert "2 models" in st.detail

    def down_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with patch("omnipilot.providers.detector._is_installed_ollama", return_value=True):
        st2 = detect_provider_status(cfg, client=httpx.Client(transport=httpx.MockTransport(down_handler)))
    assert st2.state == "installed"

    with patch("omnipilot.providers.detector._is_installed_ollama", return_value=False):
        st3 = detect_provider_status(cfg, client=httpx.Client(transport=httpx.MockTransport(down_handler)))
    assert st3.state == "missing"


def test_detect_lmstudio_cloud_and_oauth(tmp_path: Path, monkeypatch) -> None:
    lm_cfg = ProviderConfig(name="LM Studio", kind="openai_compat", base_url="http://localhost:1234/v1", model="local")

    def lm_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "qwen2.5-vl"}]})

    st_lm = detect_provider_status(lm_cfg, client=httpx.Client(transport=httpx.MockTransport(lm_handler)))
    assert st_lm.state == "ready"
    assert "1 model loaded" in st_lm.detail

    gem_cfg = ProviderConfig(
        name="Google Gemini (AI Studio)",
        kind="openai_compat",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-2.5-flash",
        api_key_env="GEMINI_API_KEY",
    )
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert detect_provider_status(gem_cfg).state == "missing"
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    st_gem = detect_provider_status(gem_cfg)
    assert st_gem.state == "ready"
    assert "GEMINI_API_KEY" in st_gem.detail

    oauth = ChatGPTOAuthManager(path=tmp_path / "oauth.json")
    oa_cfg = ProviderConfig(
        name="ChatGPT (Plus / Pro Sign-In)",
        kind="chatgpt_oauth",
        base_url="https://api.openai.com/v1",
        model="gpt-4o",
    )
    assert detect_provider_status(oa_cfg, oauth=oauth).state == "missing"


def test_settings_dialog_applies_detection_badges(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    _ = app
    cfg = AppConfig()
    with patch("omnipilot.ui.settings_dialog.detect_all_providers", return_value=({}, [])):
        dlg = SettingsDialog(cfg)

    statuses = {
        "LM Studio": ProviderStatus("LM Studio", "ready", "Running (1 model loaded)"),
        "Ollama": ProviderStatus("Ollama", "installed", "Installed (not running)"),
    }
    dlg._on_detection_finished(statuses, ["LM Studio", "Ollama", "Antigravity (use Gemini API key)"])
    assert "Ready: LM Studio" in dlg.detected_summary_label.text()
    assert "Antigravity" in dlg.detected_summary_label.text()

    # Clicking badged item must still select the raw provider key from UserRole.
    for idx in range(dlg.prov_list.count()):
        item = dlg.prov_list.item(idx)
        if item.data(Qt.ItemDataRole.UserRole) == "LM Studio":
            assert item.text().startswith("●")
            dlg.prov_list.setCurrentRow(idx)
            break
    assert dlg._current_provider_key == "LM Studio"
    assert "Running (1 model loaded)" in dlg.provider_note_label.text()
    dlg.close()
