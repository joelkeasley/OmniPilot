"""Main Qt application controller connecting hotkeys, tray, popup, voice, MCP, and agent loop."""

from __future__ import annotations

import sys
import threading
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from omnipilot.agent.loop import AgentEvent, AgentLoop
from omnipilot.config import AppConfig, load_config, save_config
from omnipilot.hotkeys import GlobalHotkeyManager
from omnipilot.providers.registry import create_provider
from omnipilot.safety import RiskLevel, SafetyGuard
from omnipilot.tools import build_default_registry
from omnipilot.tools.mcp_client import MCPManager
from omnipilot.tools.vision import capture_screen_attachment
from omnipilot.ui.popup import PopupWindow
from omnipilot.ui.settings_dialog import SettingsDialog
from omnipilot.ui.tray import OmniTray
from omnipilot.voice.stt import LocalWhisperSTT
from omnipilot.voice.tts import LocalTTS


class _Bridge(QObject):
    """Thread-safe signal bridge from background workers into the Qt UI thread."""

    hotkey_popup = Signal()
    hotkey_voice = Signal()
    hotkey_screenshot = Signal()
    agent_event = Signal(int, object)  # (run_id, event)
    agent_done = Signal(int, str, bool)  # (run_id, final_text, spoke_mode)
    confirm_request = Signal(int, str, object, str, str)  # (run_id, tool, args, risk, reason)
    status_update = Signal(str)
    voice_transcribed = Signal(bool, str)


class OmniPilotApp:
    def __init__(self, qt_app: QApplication) -> None:
        self.qt_app = qt_app
        self.qt_app.setQuitOnLastWindowClosed(False)

        self.config: AppConfig = load_config()
        self.registry = build_default_registry()
        self.mcp = MCPManager(self.registry)
        self.safety = SafetyGuard(self.config.safety)
        self.stt = LocalWhisperSTT(self.config.voice)
        self.tts = LocalTTS(self.config.voice)
        self.hotkeys = GlobalHotkeyManager()
        self.bridge = _Bridge()

        self.agent = self._create_agent()

        self._confirm_event = threading.Event()
        self._confirm_result = "deny"
        self._allow_medium_for_task = False
        self._pending_confirm_tool = ""
        self._pending_confirm_hwnd: int = 0
        self._pending_screenshot: tuple[Any, str] | None = None
        self._running_agent = False
        self._run_id = 0
        self._popup_hwnd = 0

        provider_names = list(self.config.providers.keys())
        initial_pos = (
            (int(self.config.popup_x), int(self.config.popup_y))
            if self.config.popup_x is not None and self.config.popup_y is not None
            else None
        )
        self.popup = PopupWindow(provider_names, self.config.active_provider, initial_pos=initial_pos)
        self.popup.set_background_mode(self.config.background_mode)
        self.tray = OmniTray(provider_names, self.config.active_provider)

        self._wire_signals()
        self._register_hotkeys()
        self._sync_mcp_async()

        self.tray.show()
        if not self.config.start_minimized:
            self.popup.show_centered()
        try:
            self._popup_hwnd = int(self.popup.winId())
        except Exception:
            self._popup_hwnd = 0

        self.qt_app.aboutToQuit.connect(self._shutdown)

    def _create_agent(self) -> AgentLoop:
        provider = create_provider(self.config.current_provider())
        self.safety = SafetyGuard(self.config.safety)
        return AgentLoop(
            provider=provider,
            registry=self.registry,
            safety=self.safety,
            max_steps=self.config.safety.max_agent_steps,
        )

    def _wire_signals(self) -> None:
        # Cross-thread bridge
        self.bridge.hotkey_popup.connect(self.popup.toggle_visibility)
        self.bridge.hotkey_voice.connect(self._toggle_voice)
        self.bridge.hotkey_screenshot.connect(self._screenshot_chat)
        self.bridge.agent_event.connect(self._on_agent_event)
        self.bridge.agent_done.connect(self._on_agent_done)
        self.bridge.confirm_request.connect(self._on_confirm_request)
        self.bridge.status_update.connect(self.popup.set_status)
        self.bridge.voice_transcribed.connect(self._on_voice_transcribed)

        # Popup signals
        self.popup.send_requested.connect(
            lambda text, shot: self._run_prompt(text, include_screenshot=shot, voice_mode=False)
        )
        self.popup.screen_toggled.connect(self._on_screen_toggled)
        self.popup.background_toggled.connect(self._on_background_toggled)
        self.popup.mic_toggled.connect(self._toggle_voice)
        self.popup.provider_changed.connect(self._switch_provider)
        self.popup.settings_requested.connect(self._open_settings)
        self.popup.clear_requested.connect(self._on_clear_requested)
        self.popup.cancel_requested.connect(self._on_cancel_requested)
        self.popup.confirm_responded.connect(self._on_confirm_responded)
        self.popup.position_changed.connect(self._on_popup_moved)

        # Tray signals
        self.tray.open_popup.connect(self.popup.show_centered)
        self.tray.toggle_voice.connect(self._toggle_voice)
        self.tray.screenshot_chat.connect(self._screenshot_chat)
        self.tray.provider_selected.connect(self._switch_provider)
        self.tray.open_settings.connect(self._open_settings)
        self.tray.quit_requested.connect(self.qt_app.quit)

    def _register_hotkeys(self) -> None:
        self.hotkeys.clear()
        self.hotkeys.register(self.config.hotkeys.toggle_popup, self.bridge.hotkey_popup.emit)
        self.hotkeys.register(self.config.hotkeys.toggle_voice, self.bridge.hotkey_voice.emit)
        self.hotkeys.register(self.config.hotkeys.screenshot_chat, self.bridge.hotkey_screenshot.emit)
        self.hotkeys.start()
        if self.hotkeys.registration_errors:
            errs = "; ".join(f"{k}: {v}" for k, v in self.hotkeys.registration_errors.items())
            self.popup.set_status(f"Hotkey warning: {errs}")
        else:
            self.popup.set_status(
                f"Ready | {self.config.hotkeys.toggle_popup} chat · {self.config.hotkeys.toggle_voice} voice"
            )

    def _sync_mcp_async(self) -> None:
        if not self.config.mcp_servers:
            return

        def _worker() -> None:
            self.mcp.sync(self.config.mcp_servers)
            if self.mcp.errors:
                self.bridge.status_update.emit(
                    f"MCP warning: {', '.join(self.mcp.errors.keys())}"
                )

        threading.Thread(target=_worker, daemon=True, name="omnipilot-mcp").start()

    def _switch_provider(self, name: str) -> None:
        if name not in self.config.providers:
            return
        self.config.active_provider = name
        save_config(self.config)
        self.agent = self._create_agent()
        names = list(self.config.providers.keys())
        self.popup.update_providers(names, name)
        self.tray.update_providers(names, name)
        self.popup.set_status(f"Switched to {name} ({self.config.current_provider().model})")

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.config, parent=self.popup)
        if dlg.exec():
            self.config = dlg.result_config()
            save_config(self.config)
            self.stt.config = self.config.voice
            self.tts.config = self.config.voice
            self.agent = self._create_agent()
            names = list(self.config.providers.keys())
            self.popup.update_providers(names, self.config.active_provider)
            self.tray.update_providers(names, self.config.active_provider)
            self._register_hotkeys()
            self._sync_mcp_async()

    def _on_background_toggled(self, enabled: bool) -> None:
        self.config.background_mode = enabled
        self.popup.set_background_mode(enabled)
        save_config(self.config)
        self.popup.set_status(
            "Background mode ON — prefers no-mouse, no-focus tools."
            if enabled
            else "Foreground mode — standard desktop control enabled."
        )

    def _on_clear_requested(self) -> None:
        self._pending_screenshot = None
        self.popup.set_screen_attached(False)
        self.agent.reset()

    def _capture_clean_screenshot(self) -> tuple[Any, str]:
        """Hide OmniPilot briefly so it never covers the captured screen, using the cursor's monitor."""
        import time

        was_visible = self.popup.isVisible()
        if was_visible:
            self.popup.hide()
            self.qt_app.processEvents()
            time.sleep(0.18)
        try:
            return capture_screen_attachment(monitor_at_cursor=True, draw_grid=False)
        finally:
            if was_visible:
                self.popup.show_centered()

    def _on_screen_toggled(self, checked: bool) -> None:
        if not checked:
            self._pending_screenshot = None
            self.popup.set_screen_attached(False)
            self.popup.set_status("Screenshot removed.")
            return
        self._capture_and_attach_screenshot()

    def _capture_and_attach_screenshot(self) -> None:
        try:
            att, meta = self._capture_clean_screenshot()
        except Exception as exc:
            self._pending_screenshot = None
            self.popup.set_screen_attached(False)
            self.popup.show_centered()
            self.popup.set_status(f"Screenshot failed: {exc}")
            self.popup.append_message("error", f"Screenshot failed: {exc}")
            return

        self._pending_screenshot = (att, meta)
        short = meta.split(";")[0]
        self.popup.set_screen_attached(True, tooltip=f"Attached: {short} (click to remove)")
        self.popup.show_centered()
        if not self.config.current_provider().supports_vision:
            self.popup.set_status(
                f"Captured ({short}) — Warning: '{self.config.active_provider}' has Vision disabled in Settings."
            )
        else:
            self.popup.set_status(f"Screenshot ready ({short}) — ask your question! (Click Screen to remove)")

    def _screenshot_chat(self) -> None:
        self._capture_and_attach_screenshot()

    def _toggle_voice(self) -> None:
        if not self.config.voice.enabled:
            self.popup.show_centered()
            self.popup.set_status("Voice input is disabled in Settings.")
            return

        self.popup.show_centered()
        if not self.stt.is_recording:
            ok, msg = self.stt.start_recording()
            self.popup.set_recording(ok)
            self.popup.set_status(msg if ok else f"Voice error: {msg}")
            if not ok:
                self.popup.append_message("error", msg)
            return

        self.popup.set_recording(False)
        raw_audio, sample_rate, err = self.stt.stop_recording()
        if raw_audio is None:
            self.popup.set_status(err)
            return

        self.popup.set_status("Transcribing speech locally...")

        def _transcribe() -> None:
            try:
                ok, text = self.stt.transcribe_audio(
                    raw_audio,
                    sample_rate,
                    on_status=self.bridge.status_update.emit,
                )
            except Exception as exc:
                ok, text = False, f"Voice error: {exc}"
            self.bridge.voice_transcribed.emit(ok, text)

        threading.Thread(target=_transcribe, daemon=True, name="omnipilot-stt").start()

    def _on_voice_transcribed(self, ok: bool, text: str) -> None:
        if not ok:
            self.popup.set_status(text)
            return
        self.popup.set_status("Voice captured.")
        self._run_prompt(text, include_screenshot=self.popup.screen_btn.isChecked(), voice_mode=True)

    def _run_prompt(self, text: str, include_screenshot: bool = False, voice_mode: bool = False) -> None:
        if self._running_agent:
            return
        images = []
        shot_meta = ""
        if include_screenshot:
            if self._pending_screenshot is not None:
                att, shot_meta = self._pending_screenshot
                images.append(att)
            else:
                try:
                    att, shot_meta = self._capture_clean_screenshot()
                    images.append(att)
                except Exception as exc:
                    self.popup.append_message("error", f"Screenshot failed: {exc}")
            self._pending_screenshot = None
            self.popup.set_screen_attached(False)

        self._running_agent = True
        self._allow_medium_for_task = False
        self._run_id += 1
        run_id = self._run_id
        background_mode = self.config.background_mode
        popup_hwnd = self._popup_hwnd
        self.popup.set_busy(True)
        self.popup.append_message("user", text)

        if images:
            self.popup.append_message("tool", f"Attached {shot_meta.split(';')[0]}", tool_name="screen")
            if not self.config.current_provider().supports_vision:
                self.popup.append_message(
                    "warn",
                    f"'{self.config.active_provider}' has Vision disabled in Settings → AI Providers, "
                    "so this screenshot will be ignored.",
                )

        def _confirm_fn(tool_name: str, args: dict[str, Any], risk: RiskLevel, reason: str) -> bool:
            if run_id != self._run_id:
                return False
            if risk == RiskLevel.MEDIUM and self._allow_medium_for_task:
                return True
            self._confirm_event.clear()
            self._confirm_result = "deny"
            self._pending_confirm_tool = tool_name
            self._pending_confirm_hwnd = 0
            if sys.platform == "win32":
                try:
                    import win32gui

                    fg = win32gui.GetForegroundWindow()
                    # Use cached main-thread HWND — never call QWidget.winId() from a worker thread.
                    if fg and fg != popup_hwnd:
                        self._pending_confirm_hwnd = fg
                except Exception:
                    pass
            self.bridge.confirm_request.emit(run_id, tool_name, args, risk.value, reason)
            self._confirm_event.wait()
            if run_id != self._run_id:
                return False
            approved = self._confirm_result in ("once", "task")
            if self._confirm_result == "task" and risk == RiskLevel.MEDIUM:
                self._allow_medium_for_task = True
            if (
                approved
                and self._pending_confirm_hwnd
                and tool_name in ("type_text", "press_hotkey", "mouse_click", "mouse_move", "mouse_scroll")
                and not args.get("window_title")
            ):
                try:
                    import time

                    from omnipilot.tools.apps_windows import _force_foreground

                    _force_foreground(self._pending_confirm_hwnd)
                    time.sleep(0.15)
                except Exception:
                    pass
            return approved

        def _worker() -> None:
            final = "Cancelled."
            try:
                final = self.agent.run(
                    text,
                    images=images or None,
                    voice_mode=voice_mode,
                    background_mode=background_mode,
                    on_event=lambda evt: self.bridge.agent_event.emit(run_id, evt),
                    confirm_fn=_confirm_fn,
                )
            except Exception as exc:
                final = f"Error: {exc}"
                self.bridge.agent_event.emit(run_id, AgentEvent(kind="error", text=final))
            finally:
                self.bridge.agent_done.emit(run_id, final, voice_mode)

        threading.Thread(target=_worker, daemon=True, name="omnipilot-agent").start()

    def _on_popup_moved(self, x: int, y: int) -> None:
        self.config.popup_x = x
        self.config.popup_y = y
        save_config(self.config)

    def _on_cancel_requested(self) -> None:
        """Immediately stop the active run, unblock pending confirmations, and abort in-flight LLM HTTP."""
        self._run_id += 1
        self._confirm_result = "deny"
        self._confirm_event.set()
        self.popup.hide_confirmation()
        self.agent.cancel()
        self._running_agent = False
        self._allow_medium_for_task = False
        self.popup.set_busy(False)
        self.popup.append_message("warn", "Stopped by user.")
        self.popup.set_status("Stopped.")

    def _on_confirm_request(
        self, run_id: int, tool_name: str, args: dict[str, Any], risk: str, reason: str
    ) -> None:
        if run_id != self._run_id:
            return
        self.popup.show_confirmation(tool_name, args, risk, reason)

    def _on_confirm_responded(self, choice: str) -> None:
        self._confirm_result = choice
        self._confirm_event.set()

    def _on_agent_event(self, run_id: int, event: AgentEvent) -> None:
        if run_id != self._run_id:
            return
        if event.kind == "thinking":
            self.popup.set_status(event.text)
        elif event.kind == "tool_call":
            self.popup.set_status(f"Running {event.tool_name}...")
            self.popup.append_message("tool", f"calling {event.args}", tool_name=event.tool_name)
        elif event.kind == "tool_result":
            self.popup.append_message("tool", event.text, tool_name=event.tool_name)
        elif event.kind in ("blocked", "denied", "cancelled"):
            self.popup.append_message("warn", f"{event.tool_name}: {event.text}" if event.tool_name else event.text)
        elif event.kind == "error":
            self.popup.append_message("error", event.text)
        elif event.kind == "assistant":
            self.popup.append_message("assistant", event.text)

    def _on_agent_done(self, run_id: int, final_text: str, voice_mode: bool) -> None:
        if run_id != self._run_id:
            return
        self._running_agent = False
        self._allow_medium_for_task = False
        self.popup.hide_confirmation()
        self.popup.set_busy(False)
        self.popup.set_status("Ready")
        if voice_mode and self.config.voice.tts_enabled:
            self.tts.speak(final_text)

    def _shutdown(self) -> None:
        self.hotkeys.stop()
        self.stt.cancel_recording()
        self.tts.stop()
        self.mcp.close_all()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("OmniPilot")
    _controller = OmniPilotApp(app)
    return app.exec()
