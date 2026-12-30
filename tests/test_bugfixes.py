"""Regression tests for multi-monitor vision scaling, clipboard typing, and popup focus safety."""

import os
from unittest.mock import patch

from omnipilot.config import AppConfig
from omnipilot.tools import build_default_registry
from omnipilot.tools.input_control import _resolve_coords, type_text
from omnipilot.tools.vision import ScreenshotTransform, set_last_screenshot_transform


def test_screenshot_transform_primary_and_negative_second_monitor() -> None:
    # Primary 2560x1440 downscaled to 1280x720 (2x scale)
    t_primary = ScreenshotTransform(
        origin_x=0,
        origin_y=0,
        orig_width=2560,
        orig_height=1440,
        img_width=1280,
        img_height=720,
    )
    assert t_primary.to_screen(400, 300) == (800, 600)

    # Left second monitor (negative X origin) captured at 1:1 or downscaled
    t_left = ScreenshotTransform(
        origin_x=-1920,
        origin_y=0,
        orig_width=1920,
        orig_height=1080,
        img_width=1280,
        img_height=720,
    )
    set_last_screenshot_transform(t_left)
    sx, sy, _note = _resolve_coords(640, 360, from_screenshot=True)
    assert (sx, sy) == (-960, 540)

    # Raw coords bypass transform
    rx, ry, _ = _resolve_coords(100, 200, from_screenshot=False)
    assert (rx, ry) == (100, 200)
    set_last_screenshot_transform(None)


def test_list_monitors_tool_registered() -> None:
    registry = build_default_registry()
    assert "list_monitors" in registry.names()


def test_type_text_uses_clipboard_for_long_multiline_story() -> None:
    story = "Once upon a time.\n" * 20  # > 300 chars and multiline
    with (
        patch("omnipilot.tools.input_control._paste_via_clipboard", return_value=True) as mock_paste,
        patch("omnipilot.tools.input_control._get_pyautogui") as mock_pag,
    ):
        res = type_text(story, press_enter=False, use_clipboard=True)
    assert res.ok
    assert "Pasted" in res.data
    mock_paste.assert_called_once_with(story)
    mock_pag.return_value.write.assert_not_called()


def test_popup_action_buttons_cannot_steal_keyboard_focus() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow

    app = QApplication.instance() or QApplication([])
    _ = app
    cfg = AppConfig()
    popup = PopupWindow(list(cfg.providers), cfg.active_provider)

    for btn in (
        popup.mic_btn,
        popup.send_btn,
        popup.screen_btn,
        popup.clear_btn,
        popup.settings_btn,
        popup.close_btn,
        popup.approve_btn,
        popup.approve_task_btn,
        popup.deny_btn,
    ):
        assert btn.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_discord_send_dm_registered() -> None:
    registry = build_default_registry()
    assert "discord_send_dm" in registry.names()


def test_whisper_falls_back_to_cpu_when_cublas_missing() -> None:
    import numpy as np

    from omnipilot.config import VoiceConfig
    from omnipilot.voice.stt import LocalWhisperSTT

    cfg = VoiceConfig(whisper_device="auto", whisper_compute_type="int8")
    stt = LocalWhisperSTT(cfg)
    raw = (0.2 * np.sin(2 * np.pi * 220 * np.arange(44100) / 44100)).astype(np.float32)

    calls: list[str] = []

    def fake_load(device: str, compute_type: str, on_status=None):
        calls.append(device)
        return device

    def fake_transcribe(model: str, audio):
        if model == "cuda":
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
        return "open calculator"

    with (
        patch("omnipilot.voice.stt._cuda_runtime_available", return_value=True),
        patch.object(stt, "_load_model", side_effect=fake_load),
        patch.object(stt, "_run_transcribe", side_effect=fake_transcribe),
    ):
        ok, text = stt.transcribe_audio(raw, 44100)

    assert ok
    assert text == "open calculator"
    assert calls == ["cuda", "cpu"]


def test_whisper_auto_skips_cuda_when_dll_missing_and_normalizes_audio() -> None:
    import numpy as np

    from omnipilot.config import VoiceConfig
    from omnipilot.voice.stt import LocalWhisperSTT, _prepare_audio_for_whisper

    cfg = VoiceConfig(whisper_device="auto", whisper_compute_type="int8")
    stt = LocalWhisperSTT(cfg)
    with patch("omnipilot.voice.stt._cuda_runtime_available", return_value=False):
        assert stt._effective_device() == ("cpu", "int8")

    # Quiet 48kHz audio gets resampled to 16kHz, normalized, and padded with 0.15s on each end.
    quiet = (0.02 * np.sin(2 * np.pi * 300 * np.arange(48000) / 48000)).astype(np.float32)
    prepared, err = _prepare_audio_for_whisper(quiet, 48000, max_seconds=30)
    assert err is None
    assert len(prepared) == 16000 + 2 * 2400
    assert float(np.max(np.abs(prepared))) > 0.2

    # Pure silence gives a clear, actionable message instead of hanging.
    _, silent_err = _prepare_audio_for_whisper(np.zeros(16000, dtype=np.float32), 16000, max_seconds=30)
    assert silent_err is not None
    assert "silent" in silent_err.lower()


def test_popup_remembers_position_and_config_persists_it() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow

    app = QApplication.instance() or QApplication([])
    _ = app

    cfg = AppConfig(popup_x=120, popup_y=80)
    reloaded = AppConfig.from_dict(cfg.to_dict())
    assert reloaded.popup_x == 120
    assert reloaded.popup_y == 80

    popup = PopupWindow(list(cfg.providers), cfg.active_provider, initial_pos=(120, 80))
    assert popup._user_pos == QPoint(120, 80)
    popup.show_centered()
    assert popup.pos() == QPoint(120, 80)
    popup.close()


def test_find_monitor_for_cursor_and_screen_button_state() -> None:
    from omnipilot.tools.vision import find_monitor_index_for_point

    monitors = [
        {"left": -1920, "top": 0, "width": 4480, "height": 1440},  # combined
        {"left": 0, "top": 0, "width": 2560, "height": 1440},      # primary
        {"left": -1920, "top": 0, "width": 1920, "height": 1080},  # left secondary
    ]
    assert find_monitor_index_for_point(500, 500, monitors) == 1
    assert find_monitor_index_for_point(-500, 500, monitors) == 2
    assert find_monitor_index_for_point(9999, 9999, monitors) == 1

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow

    app = QApplication.instance() or QApplication([])
    _ = app
    cfg = AppConfig()
    popup = PopupWindow(list(cfg.providers), cfg.active_provider)
    emitted: list[bool] = []
    popup.screen_toggled.connect(emitted.append)

    popup.set_screen_attached(True, "Attached: Monitor 2")
    assert popup.screen_btn.isChecked()
    assert popup.screen_btn.text() == "Screen ✓"
    popup.set_screen_attached(False)
    assert not popup.screen_btn.isChecked()
    assert popup.screen_btn.text() == "Screen"
    # Programmatic state updates must not recursively trigger capture.
    assert emitted == []
    popup.close()


def test_background_tools_registered_and_bg_mode_prompt() -> None:
    from omnipilot.agent.prompts import build_system_prompt

    registry = build_default_registry()
    names = set(registry.names())
    assert {"ui_invoke_element", "bg_click", "bg_send_text"}.issubset(names)

    fg_prompt = build_system_prompt(sorted(names), background_mode=False)
    bg_prompt = build_system_prompt(sorted(names), background_mode=True)
    assert "EXECUTION MODE — BACKGROUND" not in fg_prompt
    assert "EXECUTION MODE — BACKGROUND" in bg_prompt

    cfg = AppConfig(background_mode=True)
    assert AppConfig.from_dict(cfg.to_dict()).background_mode is True


def test_agent_cancel_aborts_provider_and_returns_cancelled(tmp_path) -> None:
    from omnipilot.agent.loop import AgentEvent, AgentLoop
    from omnipilot.config import SafetyConfig
    from omnipilot.providers.base import LLMProvider, ProviderError
    from omnipilot.safety import SafetyGuard
    from omnipilot.tools.base import ToolRegistry

    class AbortableProvider(LLMProvider):
        def __init__(self) -> None:
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

        def chat(self, messages, tools=None):
            self.cancel()
            raise ProviderError("connection closed")

    prov = AbortableProvider()
    loop = AgentLoop(prov, ToolRegistry(), SafetyGuard(SafetyConfig(), tmp_path / "audit.jsonl"))
    events: list[AgentEvent] = []
    # Pre-trigger cancel as Stop button would while provider.chat is in-flight.
    loop.cancel()
    assert prov.cancelled
    out = loop.run("Do something slow", on_event=events.append)
    # Also verify cancel called inside chat cleanly emits cancelled instead of error.
    class MidFlightCancelProvider(LLMProvider):
        def __init__(self, target_loop: AgentLoop) -> None:
            self.target_loop = target_loop

        def chat(self, messages, tools=None):
            self.target_loop.cancel()
            raise ProviderError("client closed")

    loop2 = AgentLoop(ToolRegistry() and prov, ToolRegistry(), SafetyGuard(SafetyConfig(), tmp_path / "audit2.jsonl"))
    loop2.provider = MidFlightCancelProvider(loop2)
    events2: list[AgentEvent] = []
    out2 = loop2.run("Slow request", on_event=events2.append)
    assert out2 == "Cancelled."
    assert any(e.kind == "cancelled" for e in events2)
    _ = out


def test_bg_button_nofocus_and_state_and_no_attachthreadinput() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from pathlib import Path

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow

    app = QApplication.instance() or QApplication([])
    _ = app
    cfg = AppConfig()
    popup = PopupWindow(list(cfg.providers), cfg.active_provider)
    assert popup.bg_btn.focusPolicy() == Qt.FocusPolicy.NoFocus
    emitted: list[bool] = []
    popup.background_toggled.connect(emitted.append)
    popup.set_background_mode(True)
    assert popup.bg_btn.isChecked()
    assert popup.bg_btn.text() == "BG ✓"
    assert emitted == []
    popup.close()

    # Confirm deadlock-prone AttachThreadInput call was removed from _force_foreground,
    # and ShowWindowAsync is invoked via user32 (not win32gui, which lacks it).
    src = Path(__file__).resolve().parent.parent / "omnipilot" / "tools" / "apps_windows.py"
    code = src.read_text(encoding="utf-8")
    assert "user32.AttachThreadInput" not in code
    assert "win32gui.ShowWindowAsync" not in code
    assert "user32.ShowWindowAsync" in code


def test_force_foreground_uses_user32_show_window_async() -> None:
    import sys
    import types
    from unittest.mock import MagicMock

    from omnipilot.tools.apps_windows import _force_foreground

    fake_win32gui = types.SimpleNamespace(
        IsWindow=lambda _h: True,
        IsIconic=lambda _h: True,
        GetForegroundWindow=lambda: 999,
        BringWindowToTop=MagicMock(),
        SetForegroundWindow=MagicMock(),
    )
    fake_win32con = types.SimpleNamespace(SW_RESTORE=9, SW_SHOW=5)
    fake_user32 = MagicMock()

    with (
        patch.dict(sys.modules, {"win32gui": fake_win32gui, "win32con": fake_win32con}),
        patch("ctypes.windll", types.SimpleNamespace(user32=fake_user32)),
    ):
        _force_foreground(12345)

    fake_user32.ShowWindowAsync.assert_called_once_with(12345, 9)
    fake_user32.AllowSetForegroundWindow.assert_called_once_with(0xFFFFFFFF)
    fake_win32gui.BringWindowToTop.assert_called_once_with(12345)
    fake_win32gui.SetForegroundWindow.assert_called_once_with(12345)


def test_screenshot_not_resent_on_followup_turn(tmp_path) -> None:
    from omnipilot.agent.loop import AgentLoop
    from omnipilot.config import SafetyConfig
    from omnipilot.providers.base import ImageAttachment, LLMProvider, LLMResponse
    from omnipilot.safety import SafetyGuard
    from omnipilot.tools.base import ToolRegistry

    class RecordingProvider(LLMProvider):
        def __init__(self) -> None:
            self.calls = []

        def chat(self, messages, tools=None):
            self.calls.append(list(messages))
            return LLMResponse(content="OK")

    prov = RecordingProvider()
    loop = AgentLoop(prov, ToolRegistry(), SafetyGuard(SafetyConfig(), tmp_path / "audit.jsonl"))

    # Turn 1 includes a screenshot image.
    loop.run("What is this?", images=[ImageAttachment("image/jpeg", "YWJj")])
    assert any(m.images for m in prov.calls[0])

    # Turn 2 (follow-up without a new screenshot) must NOT carry the old screenshot image.
    loop.run("Open calculator")
    assert not any(m.images for m in prov.calls[1])
