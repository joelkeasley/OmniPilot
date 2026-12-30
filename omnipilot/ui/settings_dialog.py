"""Tabbed settings dialog for AI providers, hotkeys, voice, safety, and MCP servers."""

from __future__ import annotations

import copy
import json
import threading

from PySide6.QtCore import Qt, Signal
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
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from omnipilot.config import AppConfig, MCPServerConfig, ProviderConfig
from omnipilot.providers.chatgpt_oauth import ChatGPTOAuthManager
from omnipilot.providers.registry import create_provider
from omnipilot.ui.theme import DARK_QSS
from omnipilot.voice.stt import list_input_devices


class SettingsDialog(QDialog):
    """Configures OmniPilot providers, hotkeys, voice, safety, and MCP plugins."""

    _oauth_finished = Signal(bool, str)

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("OmniPilot Settings")
        self.setStyleSheet(DARK_QSS)
        self.resize(700, 520)
        self._config = copy.deepcopy(config)
        self._current_provider_key = self._config.active_provider
        self._oauth = ChatGPTOAuthManager()
        self._oauth_finished.connect(self._on_oauth_finished)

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
        layout = QHBoxLayout(tab)

        self.prov_list = QListWidget()
        self.prov_list.setFixedWidth(185)
        for name in self._config.providers:
            self.prov_list.addItem(name)
        self.prov_list.currentTextChanged.connect(self._on_provider_selected)
        layout.addWidget(self.prov_list)

        form_wrap = QWidget()
        form = QFormLayout(form_wrap)
        self.p_kind = QComboBox()
        self.p_kind.addItems(["openai_compat", "chatgpt_oauth", "anthropic"])
        self.p_kind.currentTextChanged.connect(lambda _t: self._update_oauth_visibility())
        self.p_base_url = QLineEdit()
        self.p_model = QComboBox()
        self.p_model.setEditable(True)
        self.refresh_models_btn = QPushButton("Refresh")
        self.refresh_models_btn.clicked.connect(self._refresh_models)
        model_row = QHBoxLayout()
        model_row.addWidget(self.p_model, 1)
        model_row.addWidget(self.refresh_models_btn)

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
        form.addRow("ChatGPT Plan:", self.oauth_panel)
        form.addRow("Base URL:", self.p_base_url)
        form.addRow("Model:", model_row)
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
        items = self.prov_list.findItems(self._current_provider_key, Qt.MatchFlag.MatchExactly)
        if items:
            self.prov_list.setCurrentItem(items[0])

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
        self._load_provider_fields(name)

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
