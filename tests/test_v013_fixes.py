"""Regression tests for Format-List safety fix, Gemini model filtering, context trimming, and popup resize/export."""

import os
from pathlib import Path

from omnipilot.agent.loop import AgentLoop, _trim_history_for_context
from omnipilot.config import AppConfig, SafetyConfig
from omnipilot.providers.base import ChatMessage, LLMProvider, LLMResponse, ToolCall
from omnipilot.providers.openai_compat import _filter_models_for_endpoint
from omnipilot.safety import RiskLevel, SafetyGuard
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec


def test_format_list_allowed_but_format_drive_blocked(tmp_path: Path) -> None:
    cfg = SafetyConfig(blocked_commands=["format", "diskpart"])
    guard = SafetyGuard(cfg, audit_path=tmp_path / "audit.jsonl")

    # Harmless PowerShell Format-List / Format-Table must NOT be blocked.
    assert guard.evaluate(
        "run_powershell",
        {"command": "Get-ItemProperty HKLM:\\Software\\* | Format-List"},
        RiskLevel.HIGH,
    ).allowed
    assert guard.evaluate(
        "run_powershell",
        {"command": "Get-Process | Format-Table Name, CPU"},
        RiskLevel.HIGH,
    ).allowed

    # Actual disk format commands MUST still be blocked.
    assert not guard.evaluate("run_powershell", {"command": "format c:"}, RiskLevel.HIGH).allowed
    assert not guard.evaluate("run_powershell", {"command": "echo y | format d: /q"}, RiskLevel.HIGH).allowed


def test_gemini_model_filter_excludes_non_chat_and_prioritizes_flash_pro() -> None:
    raw = [
        "models/antigravity-preview-05-2026",
        "models/text-embedding-004",
        "models/imagen-3.0-generate-002",
        "models/gemini-3.5-flash-lite",
        "models/gemini-helium",
        "models/gemini-1.5-flash",
    ]
    out = _filter_models_for_endpoint("https://generativelanguage.googleapis.com/v1beta/openai", raw)
    assert "models/antigravity-preview-05-2026" not in out
    assert "models/text-embedding-004" not in out
    assert "models/imagen-3.0-generate-002" not in out
    assert out[0] in ("models/gemini-3.5-flash-lite", "models/gemini-helium")
    assert "models/gemini-1.5-flash" in out


def test_trim_history_compacts_old_tool_outputs_and_no_orphan_tool() -> None:
    huge = "x" * 3000
    history = [
        ChatMessage(role="user", content="Gather specs"),
        ChatMessage(role="tool", content=huge, tool_call_id="1", tool_name="run_powershell"),
        ChatMessage(role="tool", content=huge, tool_call_id="2", tool_name="run_powershell"),
        ChatMessage(role="assistant", content="Working..."),
        ChatMessage(role="user", content="Where is the file?"),
        ChatMessage(role="assistant", content="Creating it."),
    ]
    trimmed = _trim_history_for_context(history, max_total_chars=2500)
    assert trimmed[0].role != "tool"
    assert all(len(m.content) < 1000 for m in trimmed if m.role == "tool")


def test_agent_nudges_on_empty_reply_after_tool_and_reports_length(tmp_path: Path) -> None:
    class EmptyThenAnswerProvider(LLMProvider):
        def __init__(self) -> None:
            self.step = 0

        def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return LLMResponse(content="", tool_calls=[ToolCall(id="c1", name="ping", arguments={})])
            if self.step == 2:
                return LLMResponse(content="", tool_calls=[])
            return LLMResponse(content="Finished creating the Excel sheet!")

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="ping",
            description="ping",
            parameters={"type": "object", "properties": {}},
            handler=lambda: ToolResult(ok=True, data="ok"),
            risk=RiskLevel.LOW,
        )
    )
    loop = AgentLoop(EmptyThenAnswerProvider(), registry, SafetyGuard(SafetyConfig(), tmp_path / "a.jsonl"))
    assert loop.run("Make sheet") == "Finished creating the Excel sheet!"

    class LengthCutoffProvider(LLMProvider):
        def chat(self, messages, tools=None):
            return LLMResponse(content="", finish_reason="length")

    loop2 = AgentLoop(LengthCutoffProvider(), ToolRegistry(), SafetyGuard(SafetyConfig(), tmp_path / "b.jsonl"))
    out = loop2.run("Big task")
    assert "limit" in out.lower()
    assert out != "(Done)"


def test_popup_resizable_and_export_button_and_config_size() -> None:
    cfg = AppConfig(popup_width=920, popup_height=640)
    reloaded = AppConfig.from_dict(cfg.to_dict())
    assert reloaded.popup_width == 920
    assert reloaded.popup_height == 640

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow

    app = QApplication.instance() or QApplication([])
    _ = app
    popup = PopupWindow(list(cfg.providers), cfg.active_provider, initial_size=(920, 640))
    assert popup.width() == 920
    assert popup.height() == 640
    assert popup.size_grip is not None
    assert popup.export_conv_btn.focusPolicy() == Qt.FocusPolicy.NoFocus

    # Verify plain transcript captures errors, warnings, and tool lines for Notepad export.
    popup.append_message("user", "test")
    popup.append_message("tool", "calling {}", tool_name="system_info")
    popup.append_message("warn", "Blocked format")
    popup.append_message("error", "HTTP 404 model not found")
    plain = "\n".join(popup.plain_transcript())
    assert "ERROR: HTTP 404 model not found" in plain
    assert "WARNING: Blocked format" in plain
    assert "[system_info]" in plain
    popup.reset_transcript()
    assert popup.plain_transcript() == []
    popup.close()


def test_settings_dialog_stays_on_top_and_has_model_test(tmp_path: Path, monkeypatch) -> None:
    from unittest.mock import patch

    monkeypatch.setenv("APPDATA", str(tmp_path))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    _ = app
    with patch("omnipilot.ui.settings_dialog.detect_all_providers", return_value=({}, [])):
        dlg = SettingsDialog(AppConfig())
    assert bool(dlg.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
    assert dlg.test_model_btn is not None
    dlg._on_model_test_finished(True, "OK.", 0.42)
    assert "Working" in dlg.model_test_label.text()
    dlg._on_model_test_finished(False, "HTTP 429 quota exceeded", 0.31)
    assert "Failed" in dlg.model_test_label.text()
    dlg.close()
