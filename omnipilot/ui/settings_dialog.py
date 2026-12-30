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
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from omnipilot import __version__
from omnipilot.config import AppConfig, MCPServerConfig, ProviderConfig, VoiceConfig, provider_tier_note
from omnipilot.hotkeys import check_hotkey_availability, split_hotkey
from omnipilot.providers.base import ChatMessage
from omnipilot.providers.chatgpt_oauth import ChatGPTOAuthManager
from omnipilot.providers.detector import ProviderStatus, detect_all_providers
from omnipilot.providers.registry import create_provider
from omnipilot.ui.theme import DARK_QSS
from omnipilot.updater import check_for_update
from omnipilot.voice.stt import list_input_devices
from omnipilot.voice.tts import NEURAL_VOICES, LocalTTS, list_sapi_voices


class SettingsDialog(QDialog):
    """Configures OmniPilot providers, hotkeys, voice, safety, and MCP plugins."""

    _oauth_finished = Signal(bool, str)
    _detection_finished = Signal(object, object)  # (statuses_dict, companion_apps_list)
    _model_test_finished = Signal(bool, str, float)  # (ok, detail, elapsed_sec)
    _update_check_finished = Signal(object, str)  # (UpdateInfo | None, status_msg)
    _tts_preview_state = Signal(bool)
    _tts_preview_error = Signal(str)
    install_update_requested = Signal(object)  # UpdateInfo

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
        self._preview_tts = LocalTTS(
            copy.deepcopy(self._config.voice),
            on_state_change=self._tts_preview_state.emit,
        )
        self._oauth_finished.connect(self._on_oauth_finished)
        self._detection_finished.connect(self._on_detection_finished)
        self._model_test_finished.connect(self._on_model_test_finished)
        self._update_check_finished.connect(self._on_update_check_finished)
        self._tts_preview_state.connect(self._on_tts_preview_state)
        self._tts_preview_error.connect(self._on_tts_preview_error)
        self.finished.connect(lambda _r: self._preview_tts.stop())

        main_layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        main_layout.addWidget(self.tabs)

        self._build_providers_tab()
        self._build_team_tab()
        self._build_hotkeys_tab()
        self._build_voice_tab()
        self._build_safety_tab()
        self._build_mcp_tab()
        self._build_help_tab()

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

    # --- Team Roles tab ---
    def _build_team_tab(self) -> None:
        tab = QWidget()
        form = QFormLayout(tab)
        intro = QLabel(
            "Split complex tasks across multiple models when Team mode is enabled in the popup.\n"
            "Example: Planner = Google Gemini (AI Studio) or Claude · Executor = LM Studio / Ollama · Vision = vision-capable model."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #CBD5E1; font-size: 12px; margin-bottom: 6px;")
        form.addRow(intro)

        self.t_enabled = QCheckBox("Enable Team Mode by default")
        self.t_enabled.setChecked(self._config.team.enabled)
        self.t_verify = QCheckBox("Have Planner verify final result and summarize")
        self.t_verify.setChecked(self._config.team.verify_result)

        def _make_role_combo(selected: str) -> QComboBox:
            cb = QComboBox()
            cb.addItem("(Use active provider)", "")
            for name in self._config.providers:
                cb.addItem(name, name)
            if selected:
                idx = cb.findData(selected)
                if idx >= 0:
                    cb.setCurrentIndex(idx)
            return cb

        self.t_planner = _make_role_combo(self._config.team.planner_provider)
        self.t_executor = _make_role_combo(self._config.team.executor_provider)
        self.t_vision = _make_role_combo(self._config.team.vision_provider)
        self.t_max_subtasks = QSpinBox()
        self.t_max_subtasks.setRange(2, 12)
        self.t_max_subtasks.setValue(self._config.team.max_subtasks)

        form.addRow("", self.t_enabled)
        form.addRow("Planner / Coordinator:", self.t_planner)
        form.addRow("Executor (Fast Worker):", self.t_executor)
        form.addRow("Vision Specialist:", self.t_vision)
        form.addRow("Max Subtasks:", self.t_max_subtasks)
        form.addRow("", self.t_verify)
        self.tabs.addTab(tab, "Team Roles")

    # --- Hotkeys tab ---
    def _build_hotkeys_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "Pick modifier + key from the dropdowns (no typing needed). "
            "Click Check Availability to detect conflicts before saving."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #CBD5E1; font-size: 12px;")
        layout.addWidget(intro)

        form = QFormLayout()
        mod_options = [
            "Ctrl",
            "Ctrl+Shift",
            "Ctrl+Alt",
            "Alt",
            "Alt+Shift",
            "Win+Ctrl",
            "Win+Shift",
            "Win+Alt",
        ]
        key_options = (
            ["Space", "Enter", "Tab", "Escape", "Insert", "Home", "End", "PageUp", "PageDown"]
            + [chr(c) for c in range(ord("A"), ord("Z") + 1)]
            + [str(d) for d in range(10)]
            + [f"F{i}" for i in range(1, 13)]
            + ["`", "-", "=", ";", "'", ",", ".", "/"]
        )

        self._initial_hotkeys = {
            self._config.hotkeys.toggle_popup,
            self._config.hotkeys.toggle_voice,
            self._config.hotkeys.screenshot_chat,
        }

        def _make_picker(spec: str):
            mods, key = split_hotkey(spec)
            mod_cb = QComboBox()
            mod_cb.addItems(mod_options)
            if mods not in mod_options:
                mod_cb.addItem(mods)
            mod_cb.setCurrentText(mods)

            key_cb = QComboBox()
            key_cb.addItems(key_options)
            if key not in key_options:
                key_cb.addItem(key)
            key_cb.setCurrentText(key)

            status = QLabel("")
            status.setWordWrap(True)
            status.setStyleSheet("font-size: 11px; color: #94A3B8;")

            row = QHBoxLayout()
            row.addWidget(mod_cb)
            row.addWidget(QLabel("+"))
            row.addWidget(key_cb)
            row.addStretch(1)

            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setSpacing(2)
            wl.addLayout(row)
            wl.addWidget(status)

            mod_cb.currentTextChanged.connect(lambda _t: self._check_all_hotkeys())
            key_cb.currentTextChanged.connect(lambda _t: self._check_all_hotkeys())
            return wrap, mod_cb, key_cb, status

        popup_wrap, self.hk_popup_mod, self.hk_popup_key, self.hk_popup_status = _make_picker(
            self._config.hotkeys.toggle_popup
        )
        voice_wrap, self.hk_voice_mod, self.hk_voice_key, self.hk_voice_status = _make_picker(
            self._config.hotkeys.toggle_voice
        )
        shot_wrap, self.hk_shot_mod, self.hk_shot_key, self.hk_shot_status = _make_picker(
            self._config.hotkeys.screenshot_chat
        )

        form.addRow("Toggle Popup Chat:", popup_wrap)
        form.addRow("Toggle Voice Input:", voice_wrap)
        form.addRow("Screenshot + Chat:", shot_wrap)
        layout.addLayout(form)

        check_btn = QPushButton("Check Availability")
        check_btn.clicked.connect(self._check_all_hotkeys)
        layout.addWidget(check_btn, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)

        note = QLabel(
            "Note: Windows doesn't expose which exact background process owns a global hotkey. "
            "When a conflict is detected, OmniPilot shows the most likely Windows/app owner."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #94A3B8; font-size: 11px;")
        layout.addWidget(note)

        self.tabs.addTab(tab, "Hotkeys")
        self._check_all_hotkeys()

    def _hotkey_value(self, mod_cb: QComboBox, key_cb: QComboBox) -> str:
        return f"{mod_cb.currentText()}+{key_cb.currentText()}"

    def _check_all_hotkeys(self) -> None:
        entries = [
            (self.hk_popup_mod, self.hk_popup_key, self.hk_popup_status),
            (self.hk_voice_mod, self.hk_voice_key, self.hk_voice_status),
            (self.hk_shot_mod, self.hk_shot_key, self.hk_shot_status),
        ]
        chosen = [self._hotkey_value(m, k).lower() for m, k, _s in entries]
        for idx, (mod_cb, key_cb, status_lbl) in enumerate(entries):
            spec = self._hotkey_value(mod_cb, key_cb)
            if chosen.count(spec.lower()) > 1:
                status_lbl.setText("⚠ Duplicate — already assigned to another OmniPilot action above.")
                status_lbl.setStyleSheet("font-size: 11px; color: #FCA5A5;")
                continue
            ok, msg = check_hotkey_availability(spec, ignore_specs=self._initial_hotkeys)
            if ok:
                status_lbl.setText(f"● {msg}")
                status_lbl.setStyleSheet("font-size: 11px; color: #34D399;")
            else:
                status_lbl.setText(f"⚠ {msg}")
                status_lbl.setStyleSheet("font-size: 11px; color: #FBBF24;")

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
        self.v_tts = QCheckBox("Speak AI replies aloud")
        self.v_tts.setChecked(self._config.voice.tts_enabled)
        self.v_tts_engine = QComboBox()
        self.v_tts_engine.addItem("Microsoft Neural (Realistic, Online)", "edge_neural")
        self.v_tts_engine.addItem("Windows SAPI (Offline)", "sapi")
        eng_idx = self.v_tts_engine.findData(self._config.voice.tts_engine)
        if eng_idx >= 0:
            self.v_tts_engine.setCurrentIndex(eng_idx)
        self.v_tts_engine.currentIndexChanged.connect(lambda _i: self._populate_tts_voices())

        self.v_tts_voice = QComboBox()
        self.v_tts_voice.setEditable(True)

        self.v_tts_rate = QSpinBox()
        self.v_tts_rate.setRange(100, 320)
        self.v_tts_rate.setValue(self._config.voice.tts_rate)

        self.v_tts_volume = QSpinBox()
        self.v_tts_volume.setRange(0, 100)
        self.v_tts_volume.setSuffix("%")
        self.v_tts_volume.setValue(int(round(self._config.voice.tts_volume * 100)))

        preview_row = QHBoxLayout()
        self.v_tts_preview_btn = QPushButton("Preview Voice")
        self.v_tts_preview_btn.clicked.connect(self._preview_tts_voice)
        preview_row.addWidget(self.v_tts_preview_btn)
        preview_row.addStretch(1)

        self.v_tts_status = QLabel(
            "Microsoft Neural voices sound natural with no API key and automatically fall back to Windows SAPI if offline. "
            "Use the Stop Voice button on the main window (or tray menu) to cut off long replies immediately."
        )
        self.v_tts_status.setWordWrap(True)
        self.v_tts_status.setStyleSheet("font-size: 11px; color: #94A3B8;")

        form.addRow("", self.v_enabled)
        form.addRow("Microphone:", self.v_mic)
        form.addRow("Whisper Model:", self.v_model)
        form.addRow("Device:", self.v_device)
        form.addRow("Language:", self.v_lang)
        form.addRow("", self.v_vad)
        form.addRow("", self.v_tts)
        form.addRow("Voice Engine:", self.v_tts_engine)
        form.addRow("Voice:", self.v_tts_voice)
        form.addRow("TTS Speed (WPM):", self.v_tts_rate)
        form.addRow("TTS Volume:", self.v_tts_volume)
        form.addRow("", preview_row)
        form.addRow("", self.v_tts_status)
        self._populate_tts_voices(initial_voice=self._config.voice.tts_voice)
        self.tabs.addTab(tab, "Voice")

    def _populate_tts_voices(self, initial_voice: str = "") -> None:
        engine = str(self.v_tts_engine.currentData() or "edge_neural")
        current = initial_voice or self._selected_tts_voice_id()
        self.v_tts_voice.blockSignals(True)
        self.v_tts_voice.clear()
        if engine == "edge_neural":
            for vid, label in NEURAL_VOICES:
                self.v_tts_voice.addItem(label, vid)
        else:
            sapi_voices = list_sapi_voices()
            if sapi_voices:
                for vid, label in sapi_voices:
                    self.v_tts_voice.addItem(label, vid)
            else:
                self.v_tts_voice.addItem("System Default SAPI Voice", "")
        if current:
            idx = self.v_tts_voice.findData(current)
            if idx >= 0:
                self.v_tts_voice.setCurrentIndex(idx)
            elif engine == "edge_neural" and not current.startswith("HKEY_"):
                self.v_tts_voice.setEditText(current)
        self.v_tts_voice.blockSignals(False)

    def _selected_tts_voice_id(self) -> str:
        idx = self.v_tts_voice.currentIndex()
        text = self.v_tts_voice.currentText().strip()
        if idx >= 0 and text == self.v_tts_voice.itemText(idx).strip():
            data = self.v_tts_voice.itemData(idx)
            return str(data) if data is not None else text
        return text

    def _preview_tts_voice(self) -> None:
        if self._preview_tts.is_speaking:
            self._preview_tts.stop()
            return
        cfg = VoiceConfig(
            tts_enabled=True,
            tts_engine=str(self.v_tts_engine.currentData() or "edge_neural"),
            tts_voice=self._selected_tts_voice_id() or "en-US-AndrewNeural",
            tts_rate=self.v_tts_rate.value(),
            tts_volume=self.v_tts_volume.value() / 100.0,
        )
        self._preview_tts.config = cfg
        self.v_tts_status.setText("Generating preview...")
        self.v_tts_status.setStyleSheet("font-size: 11px; color: #A5B4FC;")
        self._preview_tts.speak(
            "Hi! This is OmniPilot speaking with your selected voice.",
            preview=True,
            on_error=self._tts_preview_error.emit,
        )

    def _on_tts_preview_state(self, speaking: bool) -> None:
        self.v_tts_preview_btn.setText("Stop Preview" if speaking else "Preview Voice")
        if not speaking and self.v_tts_status.text() == "Generating preview...":
            self.v_tts_status.setText("Preview finished.")
            self.v_tts_status.setStyleSheet("font-size: 11px; color: #94A3B8;")

    def _on_tts_preview_error(self, message: str) -> None:
        self.v_tts_status.setText(message)
        self.v_tts_status.setStyleSheet("font-size: 11px; color: #FBBF24;")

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

    # --- Help tab ---
    def _build_help_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        update_row = QHBoxLayout()
        self.version_label = QLabel(f"OmniPilot v{__version__}")
        self.version_label.setStyleSheet("font-weight: 600; color: #A5B4FC;")
        self.auto_update_cb = QCheckBox("Check for updates on startup")
        self.auto_update_cb.setChecked(self._config.auto_check_updates)
        self.check_update_btn = QPushButton("Check for Updates")
        self.check_update_btn.clicked.connect(self._run_update_check)
        update_row.addWidget(self.version_label)
        update_row.addSpacing(12)
        update_row.addWidget(self.auto_update_cb)
        update_row.addStretch(1)
        update_row.addWidget(self.check_update_btn)
        layout.addLayout(update_row)

        self.update_status_label = QLabel("")
        self.update_status_label.setWordWrap(True)
        self.update_status_label.setStyleSheet("font-size: 12px; color: #94A3B8;")
        self.update_status_label.hide()
        layout.addWidget(self.update_status_label)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setStyleSheet(
            "background-color: #12141D; border: 1px solid #31374D; "
            "border-radius: 6px; padding: 10px; color: #E2E8F0;"
        )
        browser.setHtml(
            """
            <h2 style="color:#A5B4FC;margin-top:0;">OmniPilot Quick Reference</h2>
            <p>OmniPilot lets local and cloud AIs control Windows apps, files, PowerShell, the browser, and screenshots using hotkeys or voice.</p>

            <h3 style="color:#93C5FD;">Top Header Buttons</h3>
            <ul>
              <li><b>Provider Dropdown</b> — Quickly switch between Ollama, LM Studio, ChatGPT (Plus/Pro Sign-In), OpenAI API, Google Gemini, Anthropic Claude, Perplexity, OpenRouter, or a custom server.</li>
              <li><b>Team (Team ✓)</b> — Multi-model mode. Splits complex tasks across your configured <i>Planner</i>, <i>Executor</i>, and <i>Vision Specialist</i> (set under <b>Team Roles</b>). Leave off for fast single-model commands.</li>
              <li><b>BG (BG ✓)</b> — Background mode. Tells the AI to prefer tools that don't move your real mouse or steal window focus (PowerShell, files, <code>ui_invoke_element</code>, <code>bg_click</code>, <code>bg_send_text</code>).</li>
              <li><b>Screen (Screen ✓)</b> — One-shot screenshot capture. Briefly hides OmniPilot, captures the monitor under your cursor, and attaches the image to your <i>next</i> message only (click again to remove).</li>
              <li><b>Clear</b> — Empties the current conversation's messages (other saved conversations stay untouched).</li>
              <li><b>Settings</b> — Opens this configuration window (always floats above the popup).</li>
              <li><b>×</b> — Hides the popup to the system tray (OmniPilot keeps running in the background for hotkeys).</li>
            </ul>

            <h3 style="color:#93C5FD;">Conversation Bar</h3>
            <ul>
              <li><b>Conversation Dropdown</b> — Switch between saved chats. On startup, OmniPilot reloads your last chat so you pick up right where you left off.</li>
              <li><b>+ New</b> — Starts a fresh conversation while keeping previous chats saved.</li>
              <li><b>Export</b> — Saves the entire visible chat (including tool outputs, warnings, and errors) to a <code>.txt</code> file and opens it in Notepad.</li>
              <li><b>Del</b> — Deletes the active conversation permanently.</li>
            </ul>

            <h3 style="color:#93C5FD;">Prompt &amp; Input Controls</h3>
            <ul>
              <li><b>Prompt Box</b> — Type a command or question. Press <b>Enter</b> to send, <b>Shift+Enter</b> for a new line, or <b>Esc</b> to hide the popup.</li>
              <li><b>Mic / Stop</b> — Starts/stops offline Whisper voice recording. Uses the microphone selected in <b>Settings → Voice</b>.</li>
              <li><b>Stop Voice</b> — Always visible next to <b>Mic</b> on the main window. Lights up red while OmniPilot is speaking a reply aloud so you can silence long responses immediately (also available in the system tray menu).</li>
              <li><b>Send / Stop</b> — Sends your prompt. While the AI is running, flips to <b>Stop</b> to immediately cancel requests and dismiss pending confirmations.</li>
              <li><b>Resize Grip (bottom-right corner)</b> — Drag to resize OmniPilot; your preferred size and dragged position are saved automatically.</li>
            </ul>

            <h3 style="color:#93C5FD;">Safety Confirmation Buttons</h3>
            <ul>
              <li><b>Allow Once</b> — Approves just this single action, then returns focus to your target app.</li>
              <li><b>Allow for This Task</b> — Auto-approves remaining <i>medium-risk</i> actions for the rest of this task (<i>high-risk</i> actions like PowerShell still ask).</li>
              <li><b>Deny</b> — Blocks this action and tells the AI you declined it.</li>
            </ul>

            <h3 style="color:#93C5FD;">Settings Tabs</h3>
            <ul>
              <li><b>AI Providers</b> — Auto-detects running local servers (<code>●</code> ready, <code>◐</code> installed, <code>○</code> not configured), shows plan/auth stipulations, includes <b>Scan</b>, <b>Refresh</b> (loads models), <b>Test</b> (confirms the model responds), and <b>Sign in with ChatGPT</b> for Plus/Pro/Business plans.</li>
              <li><b>Team Roles</b> — Assigns which provider acts as Planner, Executor, and Vision Specialist when <b>Team ✓</b> is enabled.</li>
              <li><b>Hotkeys</b> — Dropdown pickers for <i>Toggle Popup Chat</i>, <i>Toggle Voice Input</i>, and <i>Screenshot + Chat</i>, with conflict checking.</li>
              <li><b>Voice</b> — Enable/disable Whisper STT, choose your Microphone, model size, device (<code>cpu</code> recommended), VAD filter, and realistic <b>Microsoft Neural</b> text-to-speech voices (with offline Windows SAPI fallback), speed, volume, and live Preview/Stop controls.</li>
              <li><b>Safety</b> — Choose confirmation mode (<code>confirm_risky</code>, <code>always_ask</code>, <code>auto_low_medium</code>, <code>trust_all</code>), Max Agent Steps (20+ recommended for complex tasks), audit log toggle, and blocked shell patterns.</li>
              <li><b>MCP Plugins</b> — Connect external stdio MCP servers as a JSON array to give OmniPilot extra app tools.</li>
            </ul>

            <h3 style="color:#93C5FD;">System Tray Menu</h3>
            <ul>
              <li><b>Open Chat Popup</b> — Shows and focuses the popup window.</li>
              <li><b>Toggle Voice Input</b> — Starts/stops Whisper voice recording.</li>
              <li><b>Screenshot + Ask</b> — Immediately captures the monitor under your cursor and opens the popup ready for your question.</li>
              <li><b>AI Provider</b> — Quick-switch your active AI backend.</li>
              <li><b>Settings… / Quit OmniPilot</b> — Open Settings or exit completely.</li>
            </ul>

            <h3 style="color:#93C5FD;">Quick Troubleshooting Tips</h3>
            <ul>
              <li><b>LM Studio stops early:</b> Increase the model's Context Length (16k–32k) in LM Studio and bump <b>Max Agent Steps</b> under <b>Safety</b>.</li>
              <li><b>ChatGPT Plus / Pro Sign-In:</b> Paid plans only (Plus/Pro/Business); Free accounts don't support third-party plan-usage OAuth.</li>
              <li><b>Claude, Perplexity &amp; Antigravity:</b> Use an <code>ANTHROPIC_API_KEY</code> for Claude, a <code>PERPLEXITY_API_KEY</code> for Perplexity (Pro/Max subscriptions don't include API credits), or a <code>GEMINI_API_KEY</code> from Google AI Studio for Gemini (<code>gemini-3.5-flash-lite</code> / <code>gemini-helium</code> work on free-tier AI Studio keys). Consumer OAuth reuse is prohibited for Claude &amp; Antigravity.</li>
            </ul>
            """
        )
        layout.addWidget(browser)
        self.tabs.addTab(tab, "Help")

    def _run_update_check(self) -> None:
        self.check_update_btn.setEnabled(False)
        self.update_status_label.setText("Checking GitHub Releases...")
        self.update_status_label.setStyleSheet("font-size: 12px; color: #A5B4FC;")
        self.update_status_label.show()

        def _worker() -> None:
            info, msg = check_for_update()
            self._update_check_finished.emit(info, msg)

        threading.Thread(target=_worker, daemon=True, name="omnipilot-update-check").start()

    def _on_update_check_finished(self, info: object, msg: str) -> None:
        self.check_update_btn.setEnabled(True)
        if info is not None:
            self.update_status_label.setText(f"● {msg}")
            self.update_status_label.setStyleSheet("font-size: 12px; color: #34D399; font-weight: 600;")
            self.install_update_requested.emit(info)
        else:
            self.update_status_label.setText(msg)
            self.update_status_label.setStyleSheet("font-size: 12px; color: #CBD5E1;")

    def _on_save(self) -> None:
        self._stash_provider_fields()
        self._config.auto_check_updates = self.auto_update_cb.isChecked()
        self._config.team.enabled = self.t_enabled.isChecked()
        self._config.team.planner_provider = str(self.t_planner.currentData() or "")
        self._config.team.executor_provider = str(self.t_executor.currentData() or "")
        self._config.team.vision_provider = str(self.t_vision.currentData() or "")
        self._config.team.max_subtasks = self.t_max_subtasks.value()
        self._config.team.verify_result = self.t_verify.isChecked()

        self._config.hotkeys.toggle_popup = self._hotkey_value(self.hk_popup_mod, self.hk_popup_key)
        self._config.hotkeys.toggle_voice = self._hotkey_value(self.hk_voice_mod, self.hk_voice_key)
        self._config.hotkeys.screenshot_chat = self._hotkey_value(self.hk_shot_mod, self.hk_shot_key)

        self._config.voice.enabled = self.v_enabled.isChecked()
        self._config.voice.input_device = str(self.v_mic.currentData() or "")
        self._config.voice.whisper_model = self.v_model.currentText().strip() or "base.en"
        self._config.voice.whisper_device = self.v_device.currentText()
        self._config.voice.vad_filter = self.v_vad.isChecked()
        self._config.voice.language = self.v_lang.text().strip() or "en"
        self._config.voice.tts_enabled = self.v_tts.isChecked()
        self._config.voice.tts_engine = str(self.v_tts_engine.currentData() or "edge_neural")
        self._config.voice.tts_voice = self._selected_tts_voice_id() or "en-US-AndrewNeural"
        self._config.voice.tts_rate = self.v_tts_rate.value()
        self._config.voice.tts_volume = self.v_tts_volume.value() / 100.0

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
