"""Main Qt application controller connecting hotkeys, tray, popup, voice, MCP, and agent loop."""

from __future__ import annotations

import sys
import threading
import webbrowser
from typing import Any

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from omnipilot.agent.conversations import Conversation, ConversationStore
from omnipilot.agent.loop import AgentEvent, AgentLoop
from omnipilot.agent.orchestrator import TeamOrchestrator
from omnipilot.config import AppConfig, load_config, save_config
from omnipilot.hotkeys import GlobalHotkeyManager
from omnipilot.providers.base import ChatMessage
from omnipilot.providers.registry import create_provider
from omnipilot.safety import RiskLevel, SafetyGuard
from omnipilot.tools import build_default_registry
from omnipilot.tools.base import ToolResult, ToolSpec
from omnipilot.tools.mcp_client import MCPManager
from omnipilot.tools.vision import capture_screen_attachment
from omnipilot.ui.popup import PopupWindow
from omnipilot.ui.settings_dialog import SettingsDialog
from omnipilot.ui.theme import DARK_QSS
from omnipilot.ui.tray import OmniTray
from omnipilot.updater import UpdateInfo, check_for_update, download_update, launch_installer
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
    tts_state_changed = Signal(bool)
    update_check_result = Signal(object, str, bool)  # (UpdateInfo | None, msg, manual)
    update_download_progress = Signal(int, int)
    update_download_done = Signal(bool, str)  # (ok, path_or_error)


class OmniPilotApp:
    def __init__(self, qt_app: QApplication) -> None:
        self.qt_app = qt_app
        self.qt_app.setQuitOnLastWindowClosed(False)

        self.config: AppConfig = load_config()
        self.conversations = ConversationStore()
        self._current_conv: Conversation = self.conversations.get_latest_or_create()
        self.registry = build_default_registry()
        self._register_memory_tools()
        self.mcp = MCPManager(self.registry)
        self.safety = SafetyGuard(self.config.safety)
        self.stt = LocalWhisperSTT(self.config.voice)
        self.hotkeys = GlobalHotkeyManager()
        self.bridge = _Bridge()
        self.tts = LocalTTS(self.config.voice, on_state_change=self.bridge.tts_state_changed.emit)

        self.agent = self._create_agent()
        self.agent.set_history(self._current_conv.messages)

        self._confirm_event = threading.Event()
        self._confirm_result = "deny"
        self._allow_medium_for_task = False
        self._pending_confirm_tool = ""
        self._pending_confirm_hwnd: int = 0
        self._pending_screenshot: tuple[Any, str] | None = None
        self._running_agent = False
        self._run_id = 0
        self._popup_hwnd = 0
        self._active_orchestrator: TeamOrchestrator | None = None
        self._download_dialog: QProgressDialog | None = None

        provider_names = list(self.config.providers.keys())
        initial_pos = (
            (int(self.config.popup_x), int(self.config.popup_y))
            if self.config.popup_x is not None and self.config.popup_y is not None
            else None
        )
        initial_size = (
            (int(self.config.popup_width), int(self.config.popup_height))
            if self.config.popup_width is not None and self.config.popup_height is not None
            else None
        )
        self.popup = PopupWindow(
            provider_names,
            self.config.active_provider,
            initial_pos=initial_pos,
            initial_size=initial_size,
        )
        self.popup.set_background_mode(self.config.background_mode)
        self.popup.set_team_mode(self.config.team.enabled)
        self.tray = OmniTray(provider_names, self.config.active_provider)

        self._wire_signals()
        self._refresh_conversation_ui(replay=True)
        self._register_hotkeys()
        self._sync_mcp_async()

        self.tray.show()
        if not self.config.start_minimized:
            self.popup.show_centered()
        try:
            self._popup_hwnd = int(self.popup.winId())
        except Exception:
            self._popup_hwnd = 0

        if self.config.auto_check_updates:
            QTimer.singleShot(3000, lambda: self._check_for_updates(manual=False))

        self.qt_app.aboutToQuit.connect(self._shutdown)

    def _register_memory_tools(self) -> None:
        def _remember_note(note: str) -> ToolResult:
            added = self._current_conv.add_note(note)
            self.conversations.save(self._current_conv)
            if added:
                return ToolResult(ok=True, data=f"Saved to conversation memory: {note}")
            return ToolResult(ok=True, data="Already remembered (or empty note).")

        def _recall_notes() -> ToolResult:
            return ToolResult(ok=True, data=list(self._current_conv.notes))

        self.registry.register(
            ToolSpec(
                name="remember_note",
                description=(
                    "Save a short fact, user preference, contact name, file path, or workflow that worked "
                    "into this conversation's persistent memory so it is remembered across restarts."
                ),
                parameters={
                    "type": "object",
                    "properties": {"note": {"type": "string", "description": "Short memorable fact or preference."}},
                    "required": ["note"],
                },
                handler=_remember_note,
                risk=RiskLevel.LOW,
                category="memory",
            )
        )
        self.registry.register(
            ToolSpec(
                name="recall_notes",
                description="List all facts and preferences remembered in the current conversation.",
                parameters={"type": "object", "properties": {}},
                handler=_recall_notes,
                risk=RiskLevel.LOW,
                category="memory",
            )
        )

    def _persist_current_conversation(self) -> None:
        self._current_conv.messages = list(self.agent.history)
        self.conversations.save(self._current_conv)
        self._refresh_conversation_ui(replay=False)

    def _refresh_conversation_ui(self, replay: bool = False) -> None:
        summaries = self.conversations.list_summaries()
        items = [(s.id, s.title) for s in summaries]
        if not any(cid == self._current_conv.id for cid, _t in items):
            items.insert(0, (self._current_conv.id, self._current_conv.title))
        self.popup.update_conversations(items, self._current_conv.id)
        if replay:
            self.popup.reset_transcript()
            if self._current_conv.notes:
                self.popup.append_message(
                    "tool",
                    f"Remembered {len(self._current_conv.notes)} note(s) from this chat.",
                    tool_name="memory",
                )
            for msg in self._current_conv.messages:
                if msg.role == "user" and msg.content:
                    self.popup.append_message("user", msg.content)
                elif msg.role == "assistant" and msg.content:
                    self.popup.append_message("assistant", msg.content)

    def _on_conversation_selected(self, conv_id: str) -> None:
        if self._running_agent or conv_id == self._current_conv.id:
            return
        loaded = self.conversations.load(conv_id)
        if loaded is None:
            return
        self._current_conv = loaded
        self.agent.set_history(loaded.messages)
        self._pending_screenshot = None
        self.popup.set_screen_attached(False)
        self._refresh_conversation_ui(replay=True)
        self.popup.set_status(f"Resumed: {loaded.title}")

    def _on_new_conversation(self) -> None:
        self.tts.stop()
        if self._running_agent:
            self._on_cancel_requested()
        self._current_conv = self.conversations.create()
        self.agent.reset()
        self._pending_screenshot = None
        self.popup.set_screen_attached(False)
        self._refresh_conversation_ui(replay=True)
        self.popup.set_status("Started new conversation.")

    def _on_delete_conversation(self) -> None:
        self.tts.stop()
        if self._running_agent:
            self._on_cancel_requested()
        old_id = self._current_conv.id
        self.conversations.delete(old_id)
        self._current_conv = self.conversations.get_latest_or_create()
        self.agent.set_history(self._current_conv.messages)
        self._pending_screenshot = None
        self.popup.set_screen_attached(False)
        self._refresh_conversation_ui(replay=True)
        self.popup.set_status("Deleted conversation.")

    def _on_export_conversation(self) -> None:
        """Export the active conversation as a clean text file and open it in Notepad."""
        import subprocess
        from datetime import datetime

        from omnipilot.config import default_config_dir

        conv = self._current_conv
        lines: list[str] = [
            f"OmniPilot Chat Export — {conv.title}",
            f"Exported: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "=" * 60,
            "",
        ]
        if conv.notes:
            lines.append("Remembered Notes:")
            for n in conv.notes:
                lines.append(f"  - {n}")
            lines.extend(["", "-" * 60, ""])

        transcript_lines = self.popup.plain_transcript()
        if transcript_lines:
            for entry in transcript_lines:
                lines.append(f"{entry}\n")
        else:
            for msg in self.agent.history:
                if msg.role == "user":
                    lines.append(f"You:\n{msg.content}\n")
                elif msg.role == "assistant":
                    if msg.content:
                        lines.append(f"AI:\n{msg.content}\n")
                    for tc in msg.tool_calls:
                        lines.append(f"  [Tool call: {tc.name} {tc.arguments}]")
                    if msg.tool_calls:
                        lines.append("")
                elif msg.role == "tool":
                    preview = msg.content[:500] + ("..." if len(msg.content) > 500 else "")
                    lines.append(f"  [Tool result ({msg.tool_name or 'tool'}): {preview}]\n")

        safe_title = "".join(ch if ch.isalnum() or ch in (" ", "-", "_") else "_" for ch in conv.title).strip()
        safe_title = (safe_title or "chat")[:40].replace(" ", "_")
        export_dir = default_config_dir() / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        out_path = export_dir / f"{safe_title}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        out_path.write_text("\n".join(lines), encoding="utf-8")

        if sys.platform == "win32":
            subprocess.Popen(["notepad.exe", str(out_path)])
        self.popup.set_status(f"Exported chat to Notepad: {out_path.name}")

    def _on_popup_resized(self, width: int, height: int) -> None:
        self.config.popup_width = width
        self.config.popup_height = height
        save_config(self.config)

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
        self.bridge.tts_state_changed.connect(self._on_tts_state_changed)
        self.bridge.update_check_result.connect(self._on_update_check_result)
        self.bridge.update_download_progress.connect(self._on_update_download_progress)
        self.bridge.update_download_done.connect(self._on_update_download_done)

        # Popup signals
        self.popup.send_requested.connect(
            lambda text, shot: self._run_prompt(text, include_screenshot=shot, voice_mode=False)
        )
        self.popup.screen_toggled.connect(self._on_screen_toggled)
        self.popup.background_toggled.connect(self._on_background_toggled)
        self.popup.team_toggled.connect(self._on_team_toggled)
        self.popup.mic_toggled.connect(self._toggle_voice)
        self.popup.stop_voice_requested.connect(self._stop_voice_playback)
        self.popup.provider_changed.connect(self._switch_provider)
        self.popup.settings_requested.connect(self._open_settings)
        self.popup.clear_requested.connect(self._on_clear_requested)
        self.popup.cancel_requested.connect(self._on_cancel_requested)
        self.popup.confirm_responded.connect(self._on_confirm_responded)
        self.popup.position_changed.connect(self._on_popup_moved)
        self.popup.size_changed.connect(self._on_popup_resized)
        self.popup.conversation_selected.connect(self._on_conversation_selected)
        self.popup.new_conversation_requested.connect(self._on_new_conversation)
        self.popup.delete_conversation_requested.connect(self._on_delete_conversation)
        self.popup.export_conversation_requested.connect(self._on_export_conversation)

        # Tray signals
        self.tray.open_popup.connect(self.popup.show_centered)
        self.tray.toggle_voice.connect(self._toggle_voice)
        self.tray.stop_voice.connect(self._stop_voice_playback)
        self.tray.screenshot_chat.connect(self._screenshot_chat)
        self.tray.provider_selected.connect(self._switch_provider)
        self.tray.check_updates.connect(lambda: self._check_for_updates(manual=True))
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
        self.agent.set_history(self._current_conv.messages)
        names = list(self.config.providers.keys())
        self.popup.update_providers(names, name)
        self.tray.update_providers(names, name)
        self.popup.set_status(f"Switched to {name} ({self.config.current_provider().model})")

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.config, parent=self.popup)
        dlg.install_update_requested.connect(self._prompt_install_update)
        dlg.raise_()
        dlg.activateWindow()
        if dlg.exec():
            self.config = dlg.result_config()
            save_config(self.config)
            self.stt.config = self.config.voice
            self.tts.config = self.config.voice
            self.agent = self._create_agent()
            self.agent.set_history(self._current_conv.messages)
            names = list(self.config.providers.keys())
            self.popup.update_providers(names, self.config.active_provider)
            self.popup.set_team_mode(self.config.team.enabled)
            self.tray.update_providers(names, self.config.active_provider)
            self._register_hotkeys()
            self._sync_mcp_async()

    def _on_team_toggled(self, enabled: bool) -> None:
        self.config.team.enabled = enabled
        self.popup.set_team_mode(enabled)
        save_config(self.config)
        if enabled:
            p = self.config.team.planner_provider or self.config.active_provider
            e = self.config.team.executor_provider or self.config.active_provider
            self.popup.set_status(f"Team mode ON — Planner: {p} · Executor: {e}")
        else:
            self.popup.set_status(f"Single-model mode ({self.config.active_provider}).")

    def _build_orchestrator(self) -> TeamOrchestrator:
        def _resolve(name: str):
            key = name if name and name in self.config.providers else self.config.active_provider
            cfg = self.config.providers[key]
            return create_provider(cfg), f"{key}"

        planner_p, planner_l = _resolve(self.config.team.planner_provider)
        exec_p, exec_l = _resolve(self.config.team.executor_provider)
        vision_p, vision_l = _resolve(self.config.team.vision_provider)
        return TeamOrchestrator(
            planner_provider=planner_p,
            planner_label=planner_l,
            executor_provider=exec_p,
            executor_label=exec_l,
            vision_provider=vision_p,
            vision_label=vision_l,
            registry=self.registry,
            safety=self.safety,
            max_subtasks=self.config.team.max_subtasks,
            max_subtask_steps=max(6, min(self.config.safety.max_agent_steps, 15)),
            verify_result=self.config.team.verify_result,
        )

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
        self.tts.stop()
        self._pending_screenshot = None
        self.popup.set_screen_attached(False)
        self.agent.reset()
        self._current_conv.messages = []
        self.conversations.save(self._current_conv)
        self._refresh_conversation_ui(replay=False)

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

    def _on_tts_state_changed(self, speaking: bool) -> None:
        self.popup.set_speaking(speaking)
        self.tray.set_speaking(speaking)

    def _stop_voice_playback(self) -> None:
        self.tts.stop()
        self.popup.set_status("Voice playback stopped.")

    def _toggle_voice(self) -> None:
        if not self.config.voice.enabled:
            self.popup.show_centered()
            self.popup.set_status("Voice input is disabled in Settings.")
            return

        self.popup.show_centered()
        if not self.stt.is_recording:
            self.tts.stop()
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
        self.tts.stop()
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
        self._current_conv.maybe_autotitle(text)
        memory_notes = list(self._current_conv.notes)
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

        use_team = self.config.team.enabled
        orchestrator = self._build_orchestrator() if use_team else None
        self._active_orchestrator = orchestrator

        def _worker() -> None:
            final = "Cancelled."
            try:
                if orchestrator is not None:
                    final = orchestrator.run(
                        text,
                        images=images or None,
                        voice_mode=voice_mode,
                        background_mode=background_mode,
                        memory_notes=memory_notes,
                        on_event=lambda evt: self.bridge.agent_event.emit(run_id, evt),
                        confirm_fn=_confirm_fn,
                    )
                    # Record concise turn summary into conversation history for follow-ups & persistence.
                    hist_user = f"{text}\n[Screenshot was attached for this turn.]" if images else text
                    self.agent.history.append(ChatMessage(role="user", content=hist_user))
                    self.agent.history.append(ChatMessage(role="assistant", content=final))
                else:
                    final = self.agent.run(
                        text,
                        images=images or None,
                        voice_mode=voice_mode,
                        background_mode=background_mode,
                        memory_notes=memory_notes,
                        on_event=lambda evt: self.bridge.agent_event.emit(run_id, evt),
                        confirm_fn=_confirm_fn,
                    )
            except Exception as exc:
                final = f"Error: {exc}"
                self.bridge.agent_event.emit(run_id, AgentEvent(kind="error", text=final))
            finally:
                self._active_orchestrator = None
                self.bridge.agent_done.emit(run_id, final, voice_mode)

        threading.Thread(target=_worker, daemon=True, name="omnipilot-agent").start()

    def _on_popup_moved(self, x: int, y: int) -> None:
        self.config.popup_x = x
        self.config.popup_y = y
        save_config(self.config)

    def _on_cancel_requested(self) -> None:
        """Immediately stop the active run, unblock pending confirmations, and abort in-flight LLM HTTP."""
        self.tts.stop()
        self._run_id += 1
        self._confirm_result = "deny"
        self._confirm_event.set()
        self.popup.hide_confirmation()
        if self._active_orchestrator is not None:
            self._active_orchestrator.cancel()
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
        self._persist_current_conversation()
        self.popup.set_status("Ready")
        if voice_mode and self.config.voice.tts_enabled:
            self.tts.speak(final_text)

    def _check_for_updates(self, manual: bool = False) -> None:
        if manual:
            self.popup.set_status("Checking GitHub for updates...")

        def _worker() -> None:
            info, msg = check_for_update()
            self.bridge.update_check_result.emit(info, msg, manual)

        threading.Thread(target=_worker, daemon=True, name="omnipilot-updater").start()

    def _on_update_check_result(self, info: object, msg: str, manual: bool) -> None:
        if isinstance(info, UpdateInfo):
            self._prompt_install_update(info)
        elif manual:
            box = QMessageBox(self.popup)
            box.setWindowFlags(box.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            box.setWindowTitle("OmniPilot Updates")
            box.setText(msg)
            box.exec()

    def _prompt_install_update(self, info: UpdateInfo) -> None:
        size_mb = f" ({info.size_bytes / (1024 * 1024):.1f} MB)" if info.size_bytes else ""
        notes_preview = (info.notes[:450] + "...") if len(info.notes) > 450 else info.notes
        box = QMessageBox(self.popup)
        box.setWindowFlags(box.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        box.setWindowTitle(f"Update Available — {info.title}")
        box.setText(f"A new version of OmniPilot ({info.tag}) is available{size_mb}.\n\n{notes_preview}")
        btn_install = box.addButton("Download && Install", QMessageBox.ButtonRole.AcceptRole)
        btn_web = box.addButton("View on GitHub", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_install)
        box.exec()

        clicked = box.clickedButton()
        if clicked == btn_web:
            webbrowser.open(info.html_url)
            return
        if clicked == btn_install:
            self._start_update_download(info)

    def _start_update_download(self, info: UpdateInfo) -> None:
        dlg = QProgressDialog(f"Downloading {info.installer_name}...", "Cancel", 0, 100, self.popup)
        dlg.setWindowFlags(dlg.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        dlg.setWindowTitle(f"Updating to {info.tag}")
        dlg.setAutoClose(False)
        dlg.setCancelButton(None)
        dlg.setValue(0)
        dlg.show()
        self._download_dialog = dlg

        def _worker() -> None:
            try:
                path = download_update(
                    info,
                    on_progress=lambda got, total: self.bridge.update_download_progress.emit(got, total),
                )
                self.bridge.update_download_done.emit(True, str(path))
            except Exception as exc:
                self.bridge.update_download_done.emit(False, str(exc))

        threading.Thread(target=_worker, daemon=True, name="omnipilot-update-dl").start()

    def _on_update_download_progress(self, downloaded: int, total: int) -> None:
        if self._download_dialog is None:
            return
        if total > 0:
            pct = min(100, int(downloaded * 100 / total))
            self._download_dialog.setValue(pct)
            self._download_dialog.setLabelText(
                f"Downloading update... {downloaded / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB"
            )

    def _on_update_download_done(self, ok: bool, payload: str) -> None:
        if self._download_dialog is not None:
            self._download_dialog.close()
            self._download_dialog = None
        if not ok:
            box = QMessageBox(self.popup)
            box.setWindowFlags(box.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            box.setWindowTitle("Update Download Failed")
            box.setText(f"Could not download update:\n{payload}")
            box.exec()
            return
        try:
            from pathlib import Path

            launch_installer(Path(payload))
            self.qt_app.quit()
        except Exception as exc:
            box = QMessageBox(self.popup)
            box.setWindowFlags(box.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            box.setWindowTitle("Update Launch Failed")
            box.setText(f"Downloaded installer to:\n{payload}\n\nPlease run it manually.\nError: {exc}")
            box.exec()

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
