"""Modern dark glass QSS stylesheet for OmniPilot."""

DARK_QSS = """
QWidget {
    font-family: "Segoe UI", system-ui, sans-serif;
    font-size: 13px;
    color: #E8ECF4;
}

#PopupRoot {
    background-color: rgba(20, 22, 30, 244);
    border: 1px solid rgba(130, 145, 190, 90);
    border-radius: 16px;
}

#HeaderBar {
    background: transparent;
}

#BrandLabel {
    font-size: 13px;
    font-weight: 700;
    color: #A5B4FC;
    letter-spacing: 0.4px;
}

QComboBox {
    background-color: rgba(255, 255, 255, 14);
    border: 1px solid rgba(255, 255, 255, 28);
    border-radius: 8px;
    padding: 4px 10px;
    color: #E8ECF4;
    min-width: 115px;
}
QComboBox:hover {
    border-color: rgba(129, 140, 248, 160);
}
QComboBox QAbstractItemView {
    background-color: #1B1E28;
    border: 1px solid #353B52;
    selection-background-color: #4F46E5;
    color: #E8ECF4;
}

QPushButton#IconBtn {
    background-color: rgba(255, 255, 255, 12);
    border: 1px solid rgba(255, 255, 255, 22);
    border-radius: 8px;
    padding: 5px 9px;
    color: #CBD5E1;
}
QPushButton#IconBtn:hover {
    background-color: rgba(129, 140, 248, 45);
    color: #FFFFFF;
}
QPushButton#IconBtn:checked {
    background-color: rgba(99, 102, 241, 180);
    border-color: #818CF8;
    color: #FFFFFF;
}

QPushButton#MicBtn {
    background-color: rgba(255, 255, 255, 14);
    border: 1px solid rgba(255, 255, 255, 28);
    border-radius: 10px;
    padding: 7px 11px;
    font-weight: 600;
    color: #E2E8F0;
}
QPushButton#MicBtn:hover {
    background-color: rgba(99, 102, 241, 60);
}
QPushButton#MicBtn[recording="true"] {
    background-color: #DC2626;
    border-color: #F87171;
    color: #FFFFFF;
}

QPushButton#StopVoiceBtn {
    background-color: rgba(255, 255, 255, 10);
    border: 1px solid rgba(255, 255, 255, 20);
    border-radius: 10px;
    padding: 7px 11px;
    font-weight: 600;
    color: #64748B;
}
QPushButton#StopVoiceBtn[speaking="true"] {
    background-color: #DC2626;
    border-color: #F87171;
    color: #FFFFFF;
}
QPushButton#StopVoiceBtn[speaking="true"]:hover {
    background-color: #EF4444;
}

QPushButton#SendBtn {
    background-color: #4F46E5;
    border: 1px solid #6366F1;
    border-radius: 10px;
    padding: 7px 16px;
    font-weight: 600;
    color: #FFFFFF;
}
QPushButton#SendBtn:hover {
    background-color: #6366F1;
}
QPushButton#SendBtn:disabled {
    background-color: rgba(79, 70, 229, 90);
    color: rgba(255, 255, 255, 140);
}

QPushButton#DangerBtn {
    background-color: rgba(239, 68, 68, 35);
    border: 1px solid rgba(239, 68, 68, 120);
    border-radius: 8px;
    padding: 5px 12px;
    color: #FCA5A5;
    font-weight: 600;
}
QPushButton#DangerBtn:hover {
    background-color: rgba(239, 68, 68, 90);
    color: #FFFFFF;
}

QPushButton#ApproveBtn {
    background-color: #059669;
    border: 1px solid #10B981;
    border-radius: 8px;
    padding: 5px 14px;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#ApproveBtn:hover {
    background-color: #10B981;
}

QTextEdit#PromptInput {
    background-color: rgba(255, 255, 255, 12);
    border: 1px solid rgba(255, 255, 255, 30);
    border-radius: 10px;
    padding: 8px 10px;
    color: #F8FAFC;
    selection-background-color: #4F46E5;
}
QTextEdit#PromptInput:focus {
    border-color: #818CF8;
}

QTextBrowser#TranscriptView {
    background-color: rgba(10, 12, 18, 130);
    border: 1px solid rgba(255, 255, 255, 16);
    border-radius: 10px;
    padding: 8px;
    color: #E2E8F0;
}

#ConfirmBanner {
    background-color: rgba(180, 83, 9, 45);
    border: 1px solid rgba(251, 191, 36, 120);
    border-radius: 10px;
}

#StatusLabel {
    color: #94A3B8;
    font-size: 12px;
}

QDialog {
    background-color: #161822;
}
QTabWidget::pane {
    border: 1px solid #2C3144;
    border-radius: 8px;
    background-color: #1B1E2B;
    padding: 8px;
}
QTabBar::tab {
    background-color: #161822;
    border: 1px solid #2C3144;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 14px;
    color: #94A3B8;
}
QTabBar::tab:selected {
    background-color: #1B1E2B;
    color: #FFFFFF;
    font-weight: 600;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background-color: #12141D;
    border: 1px solid #31374D;
    border-radius: 6px;
    padding: 5px 8px;
    color: #F1F5F9;
}
QLineEdit:focus, QPlainTextEdit:focus {
    border-color: #818CF8;
}
QListWidget, QTableWidget {
    background-color: #12141D;
    border: 1px solid #31374D;
    border-radius: 6px;
    color: #E2E8F0;
}
"""
