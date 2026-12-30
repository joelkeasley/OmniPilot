"""Spotlight-style frameless hotkey popup chat window."""

from __future__ import annotations

import html
import json
from typing import Any

from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizeGrip,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from omnipilot.ui.theme import DARK_QSS


class _PromptEdit(QTextEdit):
    """Multi-line prompt box where Enter submits and Shift+Enter inserts a newline."""

    submitted = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class PopupWindow(QWidget):
    """Quick always-on-top popup bar triggered by global hotkey."""

    send_requested = Signal(str, bool)  # (prompt_text, include_screenshot)
    screen_toggled = Signal(bool)
    background_toggled = Signal(bool)
    team_toggled = Signal(bool)
    mic_toggled = Signal()
    stop_voice_requested = Signal()
    provider_changed = Signal(str)
    settings_requested = Signal()
    clear_requested = Signal()
    cancel_requested = Signal()
    confirm_responded = Signal(str)  # "once" | "task" | "deny"
    position_changed = Signal(int, int)
    size_changed = Signal(int, int)
    conversation_selected = Signal(str)
    new_conversation_requested = Signal()
    delete_conversation_requested = Signal()
    export_conversation_requested = Signal()

    def __init__(
        self,
        providers: list[str],
        active_provider: str,
        initial_pos: tuple[int, int] | None = None,
        initial_size: tuple[int, int] | None = None,
    ) -> None:
        super().__init__()
        self._drag_offset: QPoint | None = None
        self._user_pos: QPoint | None = (
            QPoint(initial_pos[0], initial_pos[1]) if initial_pos is not None else None
        )
        self._user_height: int | None = initial_size[1] if initial_size is not None else None
        self._init_done = False
        self._busy = False
        self._entries: list[str] = []
        self._plain_entries: list[str] = []

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(DARK_QSS)
        self.setMinimumSize(480, 180)
        start_w = max(480, initial_size[0]) if initial_size is not None else 680
        start_h = max(180, initial_size[1]) if initial_size is not None else 180
        self.resize(start_w, start_h)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self.root = QFrame()
        self.root.setObjectName("PopupRoot")
        outer.addWidget(self.root)

        layout = QVBoxLayout(self.root)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        # Header row
        header = QWidget()
        header.setObjectName("HeaderBar")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(8)

        self.brand_label = QLabel("✦ OmniPilot")
        self.brand_label.setObjectName("BrandLabel")
        h_layout.addWidget(self.brand_label)

        self.provider_combo = QComboBox()
        self.provider_combo.addItems(providers)
        if active_provider in providers:
            self.provider_combo.setCurrentText(active_provider)
        self.provider_combo.currentTextChanged.connect(self.provider_changed.emit)
        h_layout.addWidget(self.provider_combo)

        h_layout.addStretch(1)

        self.team_btn = QPushButton("Team")
        self.team_btn.setObjectName("IconBtn")
        self.team_btn.setCheckable(True)
        self.team_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.team_btn.setToolTip("Multi-model Team mode: split complex tasks across Planner, Executor, and Vision roles")
        self.team_btn.clicked.connect(self.team_toggled.emit)
        h_layout.addWidget(self.team_btn)

        self.bg_btn = QPushButton("BG")
        self.bg_btn.setObjectName("IconBtn")
        self.bg_btn.setCheckable(True)
        self.bg_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bg_btn.setToolTip("Background mode: prefer tools that don't move your mouse or steal focus")
        self.bg_btn.clicked.connect(self.background_toggled.emit)
        h_layout.addWidget(self.bg_btn)

        self.screen_btn = QPushButton("Screen")
        self.screen_btn.setObjectName("IconBtn")
        self.screen_btn.setCheckable(True)
        self.screen_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.screen_btn.setToolTip("Attach a screenshot with your next message")
        self.screen_btn.clicked.connect(self.screen_toggled.emit)
        h_layout.addWidget(self.screen_btn)

        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setObjectName("IconBtn")
        self.clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clear_btn.clicked.connect(self._on_clear_clicked)
        h_layout.addWidget(self.clear_btn)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setObjectName("IconBtn")
        self.settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.settings_btn.clicked.connect(self.settings_requested.emit)
        h_layout.addWidget(self.settings_btn)

        self.close_btn = QPushButton("×")
        self.close_btn.setObjectName("IconBtn")
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.setFixedWidth(28)
        self.close_btn.clicked.connect(self.hide)
        h_layout.addWidget(self.close_btn)

        layout.addWidget(header)

        # Compact conversation switcher row
        conv_row = QHBoxLayout()
        conv_row.setContentsMargins(0, 0, 0, 0)
        conv_row.setSpacing(6)
        self.conv_combo = QComboBox()
        self.conv_combo.setToolTip("Switch saved conversations (resumes where you left off)")
        self.conv_combo.currentIndexChanged.connect(self._on_conv_index_changed)
        conv_row.addWidget(self.conv_combo, 1)

        self.new_conv_btn = QPushButton("+ New")
        self.new_conv_btn.setObjectName("IconBtn")
        self.new_conv_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.new_conv_btn.setToolTip("Start a new conversation (keeps previous chats saved)")
        self.new_conv_btn.clicked.connect(self.new_conversation_requested.emit)
        conv_row.addWidget(self.new_conv_btn)

        self.export_conv_btn = QPushButton("Export")
        self.export_conv_btn.setObjectName("IconBtn")
        self.export_conv_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.export_conv_btn.setToolTip("Export current conversation to Notepad")
        self.export_conv_btn.clicked.connect(self.export_conversation_requested.emit)
        conv_row.addWidget(self.export_conv_btn)

        self.del_conv_btn = QPushButton("Del")
        self.del_conv_btn.setObjectName("IconBtn")
        self.del_conv_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.del_conv_btn.setToolTip("Delete the current conversation")
        self.del_conv_btn.clicked.connect(self.delete_conversation_requested.emit)
        conv_row.addWidget(self.del_conv_btn)
        layout.addLayout(conv_row)

        # Transcript (hidden until first message; grows freely when user resizes popup)
        self.transcript = QTextBrowser()
        self.transcript.setObjectName("TranscriptView")
        self.transcript.setOpenExternalLinks(True)
        self.transcript.setMinimumHeight(140)
        self.transcript.hide()
        layout.addWidget(self.transcript, 1)

        # Inline confirmation banner (shown only when safety policy requires approval)
        self.confirm_banner = QFrame()
        self.confirm_banner.setObjectName("ConfirmBanner")
        cb_layout = QVBoxLayout(self.confirm_banner)
        cb_layout.setContentsMargins(10, 8, 10, 8)
        cb_layout.setSpacing(6)
        self.confirm_label = QLabel("")
        self.confirm_label.setWordWrap(True)
        cb_layout.addWidget(self.confirm_label)
        cb_btns = QHBoxLayout()
        cb_btns.addStretch(1)
        self.deny_btn = QPushButton("Deny")
        self.deny_btn.setObjectName("DangerBtn")
        self.deny_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.deny_btn.clicked.connect(lambda: self._answer_confirm("deny"))
        self.approve_task_btn = QPushButton("Allow for This Task")
        self.approve_task_btn.setObjectName("IconBtn")
        self.approve_task_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.approve_task_btn.setToolTip("Auto-approve remaining medium-risk actions for this task (high-risk actions still ask)")
        self.approve_task_btn.clicked.connect(lambda: self._answer_confirm("task"))
        self.approve_btn = QPushButton("Allow Once")
        self.approve_btn.setObjectName("ApproveBtn")
        self.approve_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.approve_btn.clicked.connect(lambda: self._answer_confirm("once"))
        cb_btns.addWidget(self.deny_btn)
        cb_btns.addWidget(self.approve_task_btn)
        cb_btns.addWidget(self.approve_btn)
        cb_layout.addLayout(cb_btns)
        self.confirm_banner.hide()
        layout.addWidget(self.confirm_banner)

        # Input row
        input_row = QHBoxLayout()
        input_row.setSpacing(8)

        self.prompt_input = _PromptEdit()
        self.prompt_input.setObjectName("PromptInput")
        self.prompt_input.setPlaceholderText("Ask anything or command your PC... (Enter to send, Esc to hide)")
        self.prompt_input.setFixedHeight(52)
        self.prompt_input.submitted.connect(self._on_submit)
        input_row.addWidget(self.prompt_input, 1)

        self.stop_voice_btn = QPushButton("Stop Voice")
        self.stop_voice_btn.setObjectName("StopVoiceBtn")
        self.stop_voice_btn.setProperty("speaking", "false")
        self.stop_voice_btn.setEnabled(False)
        self.stop_voice_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stop_voice_btn.setToolTip("Stop voice playback immediately (lights up red while speaking)")
        self.stop_voice_btn.clicked.connect(self.stop_voice_requested.emit)
        input_row.addWidget(self.stop_voice_btn)

        self.mic_btn = QPushButton("Mic")
        self.mic_btn.setObjectName("MicBtn")
        self.mic_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mic_btn.setToolTip("Toggle local Whisper voice input")
        self.mic_btn.clicked.connect(self.mic_toggled.emit)
        input_row.addWidget(self.mic_btn)

        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("SendBtn")
        self.send_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.send_btn.clicked.connect(self._on_submit)
        input_row.addWidget(self.send_btn)

        layout.addLayout(input_row)

        # Footer status + bottom-right resize grip
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        self.status_label = QLabel("Ready — press Esc to hide")
        self.status_label.setObjectName("StatusLabel")
        footer.addWidget(self.status_label, 1)
        self.size_grip = QSizeGrip(self.root)
        self.size_grip.setFixedSize(16, 16)
        self.size_grip.setToolTip("Drag to resize OmniPilot")
        footer.addWidget(self.size_grip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(footer)

        self.installEventFilter(self)
        self._init_done = True

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._init_done and self.transcript.isVisible():
            self._user_height = self.height()
            self.size_changed.emit(self.width(), self.height())

    def eventFilter(self, obj: Any, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            ke = event  # type: ignore[assignment]
            if isinstance(ke, QKeyEvent) and ke.key() == Qt.Key.Key_Escape:
                self.hide()
                return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            pos = event.globalPosition().toPoint() - self._drag_offset
            self.move(pos)
            self._user_pos = pos
            event.accept()

    def mouseReleaseEvent(self, _event) -> None:
        if self._drag_offset is not None and self._user_pos is not None:
            self.position_changed.emit(self._user_pos.x(), self._user_pos.y())
        self._drag_offset = None

    def _is_on_any_screen(self, pos: QPoint) -> bool:
        for screen in QGuiApplication.screens():
            geo = screen.availableGeometry()
            # Consider visible if at least the top bar overlaps this screen.
            if (
                geo.left() - self.width() + 80 <= pos.x() <= geo.right() - 80
                and geo.top() - 10 <= pos.y() <= geo.bottom() - 40
            ):
                return True
        return False

    def show_centered(self) -> None:
        if self._user_pos is not None and self._is_on_any_screen(self._user_pos):
            self.move(self._user_pos)
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                x = geo.x() + (geo.width() - self.width()) // 2
                y = geo.y() + int(geo.height() * 0.16)
                self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.prompt_input.setFocus()

    def toggle_visibility(self) -> None:
        if self.isVisible() and self.isActiveWindow():
            self.hide()
        else:
            self.show_centered()

    def update_providers(self, providers: list[str], active: str) -> None:
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        self.provider_combo.addItems(providers)
        if active in providers:
            self.provider_combo.setCurrentText(active)
        self.provider_combo.blockSignals(False)

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def set_recording(self, recording: bool) -> None:
        self.mic_btn.setProperty("recording", "true" if recording else "false")
        self.mic_btn.setText("Stop" if recording else "Mic")
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)

    def set_speaking(self, speaking: bool) -> None:
        self.stop_voice_btn.setProperty("speaking", "true" if speaking else "false")
        self.stop_voice_btn.setEnabled(speaking)
        self.stop_voice_btn.style().unpolish(self.stop_voice_btn)
        self.stop_voice_btn.style().polish(self.stop_voice_btn)

    def set_team_mode(self, enabled: bool) -> None:
        self.team_btn.setChecked(enabled)
        self.team_btn.setText("Team ✓" if enabled else "Team")

    def set_background_mode(self, enabled: bool) -> None:
        self.bg_btn.setChecked(enabled)
        self.bg_btn.setText("BG ✓" if enabled else "BG")

    def set_screen_attached(self, attached: bool, tooltip: str = "") -> None:
        self.screen_btn.setChecked(attached)
        self.screen_btn.setText("Screen ✓" if attached else "Screen")
        self.screen_btn.setToolTip(tooltip or "Attach a screenshot with your next message")

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.send_btn.setText("Stop" if busy else "Send")
        self.prompt_input.setEnabled(not busy)

    def set_prompt_text(self, text: str) -> None:
        self.prompt_input.setPlainText(text)

    def append_message(self, role: str, text: str, tool_name: str = "") -> None:
        safe = html.escape(text).replace("\n", "<br>")
        if role == "user":
            block = f'<div style="margin:6px 0;color:#C7D2FE;"><b>You:</b> {safe}</div>'
            plain = f"You:\n{text}"
        elif role == "assistant":
            block = f'<div style="margin:8px 0;color:#F8FAFC;"><b>AI:</b> {safe}</div>'
            plain = f"AI:\n{text}"
        elif role == "tool":
            tname = html.escape(tool_name)
            block = f'<div style="margin:3px 0;font-size:12px;color:#94A3B8;">⚙ <i>{tname}</i> — {safe}</div>'
            plain = f"  [{tool_name or 'tool'}] {text}"
        elif role == "error":
            block = f'<div style="margin:6px 0;color:#FCA5A5;"><b>Error:</b> {safe}</div>'
            plain = f"ERROR: {text}"
        else:
            block = f'<div style="margin:4px 0;color:#FCD34D;">{safe}</div>'
            plain = f"WARNING: {text}"

        self._entries.append(block)
        self._plain_entries.append(plain)
        if not self.transcript.isVisible():
            self.transcript.show()
            target_h = self._user_height if (self._user_height and self._user_height >= 300) else 420
            self.resize(self.width(), max(self.height(), target_h))
        self.transcript.setHtml("".join(self._entries))
        sb = self.transcript.verticalScrollBar()
        sb.setValue(sb.maximum())

    def show_confirmation(self, tool_name: str, args: dict[str, Any], risk: str, reason: str) -> None:
        self.confirm_label.setText(
            f"⚠ Confirm {risk.upper()} action: {tool_name}\n"
            f"{reason}\n"
            f"Arguments: {json.dumps(args)[:280]}"
        )
        self.confirm_banner.show()
        self.show_centered()

    def hide_confirmation(self) -> None:
        self.confirm_banner.hide()

    def _answer_confirm(self, choice: str) -> None:
        self.confirm_banner.hide()
        self.confirm_responded.emit(choice)

    def _on_submit(self) -> None:
        if self._busy:
            self.cancel_requested.emit()
            return
        text = self.prompt_input.toPlainText().strip()
        if not text:
            return
        include_shot = self.screen_btn.isChecked()
        self.prompt_input.clear()
        self.send_requested.emit(text, include_shot)

    def update_conversations(self, items: list[tuple[str, str]], active_id: str) -> None:
        """Populate saved conversations dropdown with (conv_id, title) pairs."""
        self.conv_combo.blockSignals(True)
        self.conv_combo.clear()
        selected_idx = -1
        for idx, (cid, title) in enumerate(items):
            self.conv_combo.addItem(title, cid)
            if cid == active_id:
                selected_idx = idx
        if selected_idx >= 0:
            self.conv_combo.setCurrentIndex(selected_idx)
        self.conv_combo.blockSignals(False)

    def _on_conv_index_changed(self, idx: int) -> None:
        if idx < 0:
            return
        cid = self.conv_combo.itemData(idx)
        if cid:
            self.conversation_selected.emit(str(cid))

    def plain_transcript(self) -> list[str]:
        return list(self._plain_entries)

    def reset_transcript(self) -> None:
        self._entries.clear()
        self._plain_entries.clear()
        self.transcript.clear()
        self.transcript.hide()
        self.confirm_banner.hide()
        self.resize(self.width(), 180)

    def _on_clear_clicked(self) -> None:
        self.reset_transcript()
        self.clear_requested.emit()
