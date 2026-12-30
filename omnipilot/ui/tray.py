"""System tray icon and menu for OmniPilot."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon


def create_tray_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#4F46E5"))
    painter.setPen(QColor("#A5B4FC"))
    painter.drawRoundedRect(4, 4, 56, 56, 16, 16)
    painter.setPen(QColor("#FFFFFF"))
    font = painter.font()
    font.setPointSize(28)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "✦")
    painter.end()
    return QIcon(pix)


class OmniTray(QSystemTrayIcon):
    open_popup = Signal()
    toggle_voice = Signal()
    stop_voice = Signal()
    screenshot_chat = Signal()
    provider_selected = Signal(str)
    check_updates = Signal()
    open_settings = Signal()
    quit_requested = Signal()

    def __init__(self, providers: list[str], active_provider: str) -> None:
        super().__init__(create_tray_icon())
        self.setToolTip("OmniPilot — Hotkey AI Desktop Controller")
        self._menu = QMenu()
        self._speaking = False
        self._act_stop_voice: QAction | None = None
        self._rebuild(providers, active_provider)
        self.setContextMenu(self._menu)
        self.activated.connect(self._on_activated)

    def _rebuild(self, providers: list[str], active_provider: str) -> None:
        self._menu.clear()

        act_open = QAction("Open Chat Popup", self._menu)
        act_open.triggered.connect(self.open_popup.emit)
        self._menu.addAction(act_open)

        act_voice = QAction("Toggle Voice Input", self._menu)
        act_voice.triggered.connect(self.toggle_voice.emit)
        self._menu.addAction(act_voice)

        act_stop_voice = QAction("Stop Voice Playback", self._menu)
        act_stop_voice.setEnabled(self._speaking)
        act_stop_voice.triggered.connect(self.stop_voice.emit)
        self._menu.addAction(act_stop_voice)
        self._act_stop_voice = act_stop_voice

        act_shot = QAction("Screenshot + Ask", self._menu)
        act_shot.triggered.connect(self.screenshot_chat.emit)
        self._menu.addAction(act_shot)

        self._menu.addSeparator()

        prov_menu = self._menu.addMenu("AI Provider")
        for name in providers:
            act = QAction(name, prov_menu)
            act.setCheckable(True)
            act.setChecked(name == active_provider)
            act.triggered.connect(lambda _checked=False, n=name: self.provider_selected.emit(n))
            prov_menu.addAction(act)

        self._menu.addSeparator()

        act_update = QAction("Check for Updates...", self._menu)
        act_update.triggered.connect(self.check_updates.emit)
        self._menu.addAction(act_update)

        act_settings = QAction("Settings...", self._menu)
        act_settings.triggered.connect(self.open_settings.emit)
        self._menu.addAction(act_settings)

        act_quit = QAction("Quit OmniPilot", self._menu)
        act_quit.triggered.connect(self.quit_requested.emit)
        self._menu.addAction(act_quit)

    def update_providers(self, providers: list[str], active_provider: str) -> None:
        self._rebuild(providers, active_provider)

    def set_speaking(self, speaking: bool) -> None:
        self._speaking = speaking
        if self._act_stop_voice is not None:
            self._act_stop_voice.setEnabled(speaking)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.open_popup.emit()
