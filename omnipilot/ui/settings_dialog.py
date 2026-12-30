"""Tabbed settings dialog for AI providers, hotkeys, voice, safety, and MCP servers."""

from __future__ import annotations

import copy
import json
import threading
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from omnipilot.config import AppConfig, MCPServerConfig, ProviderConfig, provider_tier_note
from omnipilot.providers.base import ChatMessage
from omnipilot.providers.chatgpt_oauth import ChatGPTOAuthManager
from omnipilot.providers.detector import ProviderStatus, detect_all_providers
from omnipilot.providers.registry import create_provider
from omnipilot.ui.theme import DARK_QSS
from omnipilot.voice.stt import list_input_devices


class SettingsDialog(QDialog):
    """Configures OmniPilot providers, hotkeys, voice, safety, and MCP plugins."""

    _oauth_finished = Signal(bool, str)
    _detection_finished = Signal(object, object)  # (statuses_dict, companion_apps_list)
    _model_test_finished = Signal(bool, str, float)  # (ok, detail, elapsed_sec)

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("OmniPilot Settings")
        # Match main popup's stays-on-top flag so Settings always opens in front of it.
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setStyleSheet(DARK_QSS)
        self.resize(760, 580)
        self._config = copy.deepcopy(config)
        self._current_provider_key = self._config.active_provider
        self._oauth = ChatGPTOAuthManager()
        self._statuses: dict[str, ProviderStatus] = {}
        self._oauth_finished.connect(self._on_oauth_finished)
        self._detection_finished.connect(self._on_detection_finished)
        self._model_test_finished.connect(self._on_model_test_finished)

        main_layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        main_layout.addWidget(self.tabs)

        self._build_providers_tab()
        self._build_hotkeys_tab()
        self._build_voice_tab()
        self._build_safety_tab()
        self._build_mcp_tab()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        main_layout.addWidget(buttons)

    def result_config(self) -> AppConfig:
        return self._config

    # --- Providers tab ---
    def _build_providers_tab(self) -> None:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setSpacing(8)

        # Detected AI bar at top
        detect_row = QHBoxLayout()
        self.detected_summary_label = QLabel("Scanning for local & configured AI providers...")
        self.detected_summary_label.setWordWrap(True)
        self.detected_summary_label.setStyleSheet(
            "background-color: rgba(16, 185, 129, 18); "
            "border: 1px solid rgba(52, 211, 153, 60); "
            "border-radius: 6px; padding: 6px 10px; color: #CBD5E1; font-size: 12px;"
        )
        self.rescan_btn = QPushButton("Scan")
        self.rescan_btn.setFixedWidth(68)
        self.rescan_btn.setToolTip("Re-check running local AI servers, installed apps, and configured API keys")
        self.rescan_btn.clicked.connect(self._run_provider_detection)
        detect_row.addWidget(self.detected_summary_label, 1)
        detect_row.addWidget(self.rescan_btn)
        outer.addLayout(detect_row)

        layout = QHBoxLayout()
        outer.addLayout(layout, 1)

        self.prov_list = QListWidget()
        self.prov_list.setFixedWidth(215)
        for name in self._config.providers:
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, name)
            self.prov_list.addItem(item)
        self.prov_list.currentItemChanged.connect(self._on_provider_item_changed)
        layout.addWidget(self.prov_list)

        form_wrap = QWidget()
        form = QFormLayout(form_wrap)
        self.p_kind = QComboBox()
        self.p_kind.addItems(["openai_compat", "chatgpt_oauth", "anthropic"])
        self.p_kind.currentTextChanged.connect(lambda _t: self._update_oauth_visibility())

        self.provider_note_label = QLabel("")
        self.provider_note_label.setWordWrap(True)
        self.provider_note_label.setStyleSheet(
            "background-color: rgba(99, 102, 241, 22); "
            "border: 1px solid rgba(129, 140, 248, 70); "
            "border-radius: 6px; padding: 6px 8px; color: #CBD5E1; font-size: 12px;"
        )

        self.p_base_url = QLineEdit()
        self.p_model = QComboBox()
        self.p_model.setEditable(True)
        self.refresh_models_btn = QPushButton("Refresh")
        self.refresh_models_btn.clicked.connect(self._refresh_models)
        self.test_model_btn = QPushButton("Test")
        self.test_model_btn.setToolTip("Send a tiny test prompt to confirm this provider and model actually work")
        self.test_model_btn.clicked.connect(self._test_selected_model)
        model_row = QHBoxLayout()
        model_row.addWidget(self.p_model, 1)
        model_row.addWidget(self.refresh_models_btn)
        model_row.addWidget(self.test_model_btn)

        self.model_test_label = QLabel("")
        self.model_test_label.setWordWrap(True)
        self.model_test_label.hide()

        # ChatGPT Plus/Pro OAuth panel (shown when adapter == chatgpt_oauth)
        self.oauth_panel = QWidget()
        oauth_layout = QVBoxLayout(self.oauth_panel)
        oauth_layout.setContentsMargins(0, 4, 0, 4)
        oauth_layout.setSpacing(6)
        self.oauth_status_label = QLabel("Not signed in")
        self.oauth_status_label.setWordWrap(True)
        oauth_btn_row = QHBoxLayout()
        self.oauth_signin_btn = QPushButton("Sign in with ChatGPT")
        self.oauth_signin_btn.setObjectName("ApproveBtn")
        self.oauth_signin_btn.clicked.connect(self._start_chatgpt_signin)
        self.oauth_signout_btn = QPushButton("Sign Out")
        self.oauth_signout_btn.clicked.connect(self._chatgpt_signout)
        oauth_btn_row.addWidget(self.oauth_signin_btn)
        oauth_btn_row.addWidget(self.oauth_signout_btn)
        oauth_btn_row.addStretch(1)
        oauth_layout.addWidget(self.oauth_status_label)
        oauth_layout.addLayout(oauth_btn_row)

        self.p_api_key_label = QLabel("API Key:")
        self.p_api_key = QLineEdit()
        self.p_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.p_api_key.setPlaceholderText("Leave blank to use env var")
        self.p_api_key_env_label = QLabel("API Key Env:")
        self.p_api_key_env = QLineEdit()
        self.p_api_key_env.setPlaceholderText("e.g. OPENAI_API_KEY")
        self.p_vision = QCheckBox("Supports vision (screenshots)")
        self.p_tools = QCheckBox("Supports tool calling")
        self.p_temp = QDoubleSpinBox()
        self.p_temp.setRange(0.0, 2.0)
        self.p_temp.setSingleStep(0.1)
        self.p_active_btn = QPushButton("Set as Active Provider")
        self.p_active_btn.clicked.connect(self._set_active_provider)

        form.addRow("Adapter:", self.p_kind)
        form.addRow("Plan / Auth:", self.provider_note_label)
        form.addRow("ChatGPT Plan:", self.oauth_panel)
        form.addRow("Base URL:", self.p_base_url)
        form.addRow("Model:", model_row)
        form.addRow("", self.model_test_label)
        form.addRow(self.p_api_key_label, self.p_api_key)
        form.addRow(self.p_api_key_env_label, self.p_api_key_env)
        form.addRow("Temperature:", self.p_temp)
        form.addRow("", self.p_vision)
        form.addRow("", self.p_tools)
        form.addRow("", self.p_active_btn)
        self._p_form = form

        layout.addWidget(form_wrap, 1)
        self.tabs.addTab(tab, "AI Providers")

        self._load_provider_fields(self._current_provider_key)
        for idx in range(self.prov_list.count()):
            item = self.prov_list.item(idx)
            if item.data(Qt.ItemDataRole.UserRole) == self._current_provider_key:
                self.prov_list.setCurrentRow(idx)
                break
        self._run_provider_detection()

    def _run_provider_detection(self) -> None:
        self.rescan_btn.setEnabled(False)
        self.detected_summary_label.setText("Scanning for local & configured AI providers...")
        cfg_snapshot = copy.deepcopy(self._config)

        def _worker() -> None:
            try:
                statuses, companions = detect_all_providers(cfg_snapshot, oauth=self._oauth)
            except Exception:
                statuses, companions = {}, []
            self._detection_finished.emit(statuses, companions)

        threading.Thread(target=_worker, daemon=True, name="omnipilot-detect").start()

    def _on_detection_finished(self, statuses: dict[str, ProviderStatus], companions: list[str]) -> None:
        self.rescan_btn.setEnabled(True)
        self._statuses = statuses or {}
        color_map = {
            "ready": ("●", "#34D399"),
            "installed": ("◐", "#FBBF24"),
            "missing": ("○", "#64748B"),
        }
        ready_names: list[str] = []
        for idx in range(self.prov_list.count()):
            item = self.prov_list.item(idx)
            key = str(item.data(Qt.ItemDataRole.UserRole) or item.text())
            st = self._statuses.get(key)
            if st is None:
                continue
            dot, hex_color = color_map.get(st.state, ("○", "#64748B"))
            item.setText(f"{dot}  {key}")
            item.setForeground(QColor(hex_color if st.state != "missing" else "#94A3B8"))
            item.setToolTip(f"{key}: {st.detail}")
            if st.state == "ready":
                ready_names.append(key)

        parts: list[str] = []
        if ready_names:
            parts.append(f"Ready: {', '.join(ready_names)}")
        if companions:
            parts.append(f"Installed on PC: {', '.join(companions)}")
        self.detected_summary_label.setText(
            "  |  ".join(parts) if parts else "No running local AI servers or API keys detected yet."
        )
        self._update_oauth_visibility()

    def _on_provider_item_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current is None:
            return
        name = str(current.data(Qt.ItemDataRole.UserRole) or current.text())
        self._on_provider_selected(name)

    def _stash_provider_fields(self) -> None:
        key = self._current_provider_key
        if not key or key not in self._config.providers:
            return
        self._config.providers[key] = ProviderConfig(
            name=key,
            kind=self.p_kind.currentText(),
            base_url=self.p_base_url.text().strip(),
            model=self.p_model.currentText().strip(),
            api_key=self.p_api_key.text().strip(),
            api_key_env=self.p_api_key_env.text().strip(),
            supports_vision=self.p_vision.isChecked(),
            supports_tools=self.p_tools.isChecked(),
            temperature=self.p_temp.value(),
        )

    def _load_provider_fields(self, key: str) -> None:
        cfg = self._config.providers.get(key)
        if not cfg:
            return
        self.p_kind.setCurrentText(cfg.kind)
        self.p_base_url.setText(cfg.base_url)
        self.p_model.clear()
        self.p_model.addItem(cfg.model)
        self.p_model.setCurrentText(cfg.model)
        self.p_api_key.setText(cfg.api_key)
        self.p_api_key_env.setText(cfg.api_key_env)
        self.p_vision.setChecked(cfg.supports_vision)
        self.p_tools.setChecked(cfg.supports_tools)
        self.p_temp.setValue(cfg.temperature)
        self._update_oauth_visibility()

    def _update_oauth_visibility(self) -> None:
        is_oauth = self.p_kind.currentText() == "chatgpt_oauth"
        note = provider_tier_note(self._current_provider_key, self.p_kind.currentText())
        st = self._statuses.get(self._current_provider_key)
        if st is not None:
            note = f"Status: {st.detail}\n{note}"
        self.provider_note_label.setText(note)
        self._p_form.setRowVisible(self.oauth_panel, is_oauth)
        self._p_form.setRowVisible(self.p_api_key, not is_oauth)
        self._p_form.setRowVisible(self.p_api_key_env, not is_oauth)
        if is_oauth:
            signed_in, status_text = self._oauth.status()
            color = "#34D399" if signed_in else "#94A3B8"
            self.oauth_status_label.setText(status_text)
            self.oauth_status_label.setStyleSheet(f"color: {color}; font-weight: 600;")
            self.oauth_signout_btn.setEnabled(signed_in)

    def _start_chatgpt_signin(self) -> None:
        self.oauth_signin_btn.setEnabled(False)
        self.oauth_status_label.setText("Opening browser — approve 'Use your ChatGPT plan' to connect...")
        self.oauth_status_label.setStyleSheet("color: #A5B4FC;")

        def _worker() -> None:
            try:
                label = self._oauth.sign_in_interactive()
                self._oauth_finished.emit(True, label)
            except Exception as exc:
                self._oauth_finished.emit(False, str(exc))

        threading.Thread(target=_worker, daemon=True, name="omnipilot-oauth").start()

    def _on_oauth_finished(self, ok: bool, message: str) -> None:
        self.oauth_signin_btn.setEnabled(True)
        self._update_oauth_visibility()
        if ok:
            self._config.active_provider = self._current_provider_key
            QMessageBox.information(
                self,
                "ChatGPT Connected",
                f"Signed in as {message}!\nClick Refresh to load models from your ChatGPT plan, then click Save.",
            )
        else:
            self.oauth_status_label.setText(f"Sign-in failed: {message}")
            self.oauth_status_label.setStyleSheet("color: #FCA5A5;")
            QMessageBox.warning(self, "ChatGPT Sign-In Failed", message)

    def _chatgpt_signout(self) -> None:
        self._oauth.sign_out()
        self._update_oauth_visibility()

    def _on_provider_selected(self, name: str) -> None:
        if not name:
            return
        self._stash_provider_fields()
        self._current_provider_key = name
        self.model_test_label.hide()
        self._load_provider_fields(name)

    def _test_selected_model(self) -> None:
        self._stash_provider_fields()
        cfg = copy.deepcopy(self._config.providers[self._current_provider_key])
        cfg.max_tokens = min(cfg.max_tokens, 64)
        cfg.timeout_seconds = 25.0
        self.test_model_btn.setEnabled(False)
        self.model_test_label.setText(f"Testing {cfg.name} / {cfg.model}...")
        self.model_test_label.setStyleSheet("color: #A5B4FC; font-size: 12px;")
        self.model_test_label.show()

        def _worker() -> None:
            t0 = time.monotonic()
            try:
                provider = create_provider(cfg)
                resp = provider.chat([ChatMessage(role="user", content="Reply with just OK.")])
                elapsed = time.monotonic() - t0
                snippet = (resp.content or "(empty response)").strip().replace("\n", " ")[:120]
                ok = bool(resp.content and resp.content.strip())
                self._model_test_finished.emit(ok, snippet, elapsed)
            except Exception as exc:
                elapsed = time.monotonic() - t0
                self._model_test_finished.emit(False, str(exc)[:300], elapsed)

        threading.Thread(target=_worker, daemon=True, name="omnipilot-model-test").start()

    def _on_model_test_finished(self, ok: bool, detail: str, elapsed: float) -> None:
        self.test_model_btn.setEnabled(True)
        model = self.p_model.currentText().strip()
        if ok:
            self.model_test_label.setText(f"✅ Working — {model} responded in {elapsed:.1f}s: \"{detail}\"")
            self.model_test_label.setStyleSheet("color: #34D399; font-size: 12px; font-weight: 600;")
        else:
            self.model_test_label.setText(f"❌ Failed ({elapsed:.1f}s) — {detail}")
            self.model_test_label.setStyleSheet("color: #FCA5A5; font-size: 12px;")
        self.model_test_label.show()

    def _set_active_provider(self) -> None:
        self._stash_provider_fields()
        self._config.active_provider = self._current_provider_key
        QMessageBox.information(self, "Active Provider", f"Active provider set to '{self._current_provider_key}'.")

    def _refresh_models(self) -> None:
        self._stash_provider_fields()
        cfg = self._config.providers[self._current_provider_key]
        provider = create_provider(cfg)
        models = provider.list_models()
        if not models:
            QMessageBox.warning(
                self,
                "Model Discovery",
                f"Could not fetch models from {cfg.base_url}.\nMake sure Ollama/LM Studio is running or your API key is valid.",
            )
            return
        current = self.p_model.currentText()
        self.p_model.clear()
        self.p_model.addItems(models)
        if current in models:
            self.p_model.setCurrentText(current)

    # --- Hotkeys tab ---
    def _build_hotkeys_tab(self) -> None:
        tab = QWidget()
        form = QFormLayout(tab)
        self.hk_popup = QLineEdit(self._config.hotkeys.toggle_popup)
        self.hk_voice = QLineEdit(self._config.hotkeys.toggle_voice)
        self.hk_shot = QLineEdit(self._config.hotkeys.screenshot_chat)
        form.addRow("Toggle Popup Chat:", self.hk_popup)
        form.addRow("Toggle Voice Input:", self.hk_voice)
        form.addRow("Screenshot + Chat:", self.hk_shot)
        form.addRow("", QLabel("Examples: Ctrl+Space, Ctrl+Shift+Space, Alt+Space, Ctrl+Shift+K"))
        self.tabs.addTab(tab, "Hotkeys")

    # --- Voice tab ---
    def _build_voice_tab(self) -> None:
        tab = QWidget()
        form = QFormLayout(tab)
        self.v_enabled = QCheckBox("Enable local Whisper voice input")
        self.v_enabled.setChecked(self._config.voice.enabled)
        self.v_model = QComboBox()
        self.v_model.setEditable(True)
        self.v_model.addItems(["tiny.en", "base.en", "small.en", "medium.en", "large-v3-turbo"])
        self.v_model.setCurrentText(self._config.voice.whisper_model)
        self.v_device = QComboBox()
        self.v_device.addItems(["cpu", "auto", "cuda"])
        self.v_device.setCurrentText(self._config.voice.whisper_device)
        self.v_mic = QComboBox()
        self.v_mic.addItem("System Default", "")
        for _idx, name in list_input_devices():
            self.v_mic.addItem(name, name)
        if self._config.voice.input_device:
            found = self.v_mic.findData(self._config.voice.input_device)
            if found >= 0:
                self.v_mic.setCurrentIndex(found)
        self.v_vad = QCheckBox("Use aggressive VAD filter (may clip quiet opening words)")
        self.v_vad.setChecked(self._config.voice.vad_filter)
        self.v_lang = QLineEdit(self._config.voice.language)
        self.v_tts = QCheckBox("Speak AI replies aloud (Windows SAPI)")
        self.v_tts.setChecked(self._config.voice.tts_enabled)
        self.v_tts_rate = QSpinBox()
        self.v_tts_rate.setRange(100, 320)
        self.v_tts_rate.setValue(self._config.voice.tts_rate)

        form.addRow("", self.v_enabled)
        form.addRow("Microphone:", self.v_mic)
        form.addRow("Whisper Model:", self.v_model)
        form.addRow("Device:", self.v_device)
        form.addRow("Language:", self.v_lang)
        form.addRow("", self.v_vad)
        form.addRow("", self.v_tts)
        form.addRow("TTS Speed (WPM):", self.v_tts_rate)
        self.tabs.addTab(tab, "Voice")

    # --- Safety tab ---
    def _build_safety_tab(self) -> None:
        tab = QWidget()
        form = QFormLayout(tab)
        self.s_mode = QComboBox()
        self.s_mode.addItems(["confirm_risky", "always_ask", "auto_low_medium", "trust_all"])
        self.s_mode.setCurrentText(self._config.safety.mode)
        self.s_steps = QSpinBox()
        self.s_steps.setRange(1, 30)
        self.s_steps.setValue(self._config.safety.max_agent_steps)
        self.s_audit = QCheckBox("Write action audit log (audit.jsonl)")
        self.s_audit.setChecked(self._config.safety.audit_log_enabled)
        self.s_blocked = QPlainTextEdit("\n".join(self._config.safety.blocked_commands))
        self.s_blocked.setMaximumHeight(130)

        form.addRow("Confirmation Mode:", self.s_mode)
        form.addRow("Max Agent Steps:", self.s_steps)
        form.addRow("", self.s_audit)
        form.addRow("Blocked Command Patterns:", self.s_blocked)
        self.tabs.addTab(tab, "Safety")

    # --- MCP tab ---
    def _build_mcp_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(
            QLabel(
                "Configure external MCP stdio servers as a JSON array.\n"
                "Example: [{\"name\": \"filesystem\", \"command\": \"npx\", \"args\": [\"-y\", \"@modelcontextprotocol/server-filesystem\", \"C:\\\\Users\"]}]"
            )
        )
        self.mcp_edit = QPlainTextEdit(
            json.dumps(
                [
                    {
                        "name": s.name,
                        "command": s.command,
                        "args": s.args,
                        "env": s.env,
                        "enabled": s.enabled,
                    }
                    for s in self._config.mcp_servers
                ],
                indent=2,
            )
        )
        layout.addWidget(self.mcp_edit, 1)
        self.tabs.addTab(tab, "MCP Plugins")

    def _on_save(self) -> None:
        self._stash_provider_fields()
        self._config.hotkeys.toggle_popup = self.hk_popup.text().strip() or "Ctrl+Space"
        self._config.hotkeys.toggle_voice = self.hk_voice.text().strip() or "Ctrl+Shift+Space"
        self._config.hotkeys.screenshot_chat = self.hk_shot.text().strip() or "Ctrl+Shift+S"

        self._config.voice.enabled = self.v_enabled.isChecked()
        self._config.voice.input_device = str(self.v_mic.currentData() or "")
        self._config.voice.whisper_model = self.v_model.currentText().strip() or "base.en"
        self._config.voice.whisper_device = self.v_device.currentText()
        self._config.voice.vad_filter = self.v_vad.isChecked()
        self._config.voice.language = self.v_lang.text().strip() or "en"
        self._config.voice.tts_enabled = self.v_tts.isChecked()
        self._config.voice.tts_rate = self.v_tts_rate.value()

        self._config.safety.mode = self.s_mode.currentText()
        self._config.safety.max_agent_steps = self.s_steps.value()
        self._config.safety.audit_log_enabled = self.s_audit.isChecked()
        self._config.safety.blocked_commands = [
            line.strip() for line in self.s_blocked.toPlainText().splitlines() if line.strip()
        ]

        try:
            raw_mcp = json.loads(self.mcp_edit.toPlainText().strip() or "[]")
            if not isinstance(raw_mcp, list):
                raise ValueError("MCP config must be a JSON array.")
            self._config.mcp_servers = [MCPServerConfig(**item) for item in raw_mcp]
        except Exception as exc:
            QMessageBox.critical(self, "Invalid MCP JSON", str(exc))
            return

        self.accept()
