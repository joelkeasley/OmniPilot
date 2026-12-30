"""Tests for realistic neural TTS helpers, instant stop playback, and UI controls."""

from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from omnipilot.config import AppConfig, VoiceConfig
from omnipilot.voice.tts import (
    NEURAL_VOICES,
    LocalTTS,
    clean_text_for_speech,
    wpm_to_edge_rate,
)


def test_clean_text_for_speech_strips_markdown_and_code() -> None:
    raw = (
        "## Summary\n"
        "Here is a **great** [link](https://example.com) and `inline_code`.\n"
        "```python\nprint('secret')\n```\n"
        "Visit https://foo.bar/baz for details."
    )
    cleaned = clean_text_for_speech(raw)
    assert "```" not in cleaned
    assert "print(" not in cleaned
    assert "https://" not in cleaned
    assert "link" in cleaned
    assert "Code block omitted." in cleaned
    assert "**" not in cleaned
    assert "##" not in cleaned


def test_clean_text_for_speech_truncates_at_sentence() -> None:
    text = "First sentence here. Second sentence right after. Third very long sentence that goes past limit."
    out = clean_text_for_speech(text, max_chars=52)
    assert out.endswith(".")
    assert len(out) <= 52
    assert "Third" not in out


def test_wpm_to_edge_rate() -> None:
    assert wpm_to_edge_rate(185) == "+0%"
    assert wpm_to_edge_rate(222) == "+20%"
    assert wpm_to_edge_rate(50) == "-50%"
    assert wpm_to_edge_rate(500) == "+75%"


def test_voice_config_backward_compat_and_default_voice() -> None:
    cfg = AppConfig.from_dict({"voice": {"tts_enabled": True, "tts_rate": 200}})
    assert cfg.voice.tts_enabled is True
    assert cfg.voice.tts_engine == "edge_neural"
    assert cfg.voice.tts_rate == 200
    voice_ids = [vid for vid, _label in NEURAL_VOICES]
    assert cfg.voice.tts_voice in voice_ids


def test_speak_respects_enabled_and_preview() -> None:
    cfg = VoiceConfig(tts_enabled=False)
    called: list[str] = []
    tts = LocalTTS(cfg)
    tts._speak_edge = lambda text, *args: called.append(text)  # type: ignore[method-assign]

    tts.speak("Should not speak")
    time.sleep(0.05)
    assert called == []

    tts.speak("Preview speaks anyway", preview=True)
    deadline = time.monotonic() + 1.0
    while not called and time.monotonic() < deadline:
        time.sleep(0.02)
    assert called == ["Preview speaks anyway"]


def test_stop_interrupts_active_playback_immediately() -> None:
    states: list[bool] = []
    started = threading.Event()
    stopped_flag = threading.Event()
    tts = LocalTTS(VoiceConfig(tts_enabled=True), on_state_change=states.append)

    def _fake_edge(text, voice, rate, volume, cancel_event):
        started.set()
        cancel_event.wait(timeout=5.0)
        if cancel_event.is_set():
            stopped_flag.set()

    tts._speak_edge = _fake_edge  # type: ignore[method-assign]
    tts.speak("This is a very long reply that the user wants to cut off immediately.")
    assert started.wait(timeout=1.0)
    assert tts.is_speaking is True

    t0 = time.monotonic()
    tts.stop()
    elapsed = time.monotonic() - t0
    assert elapsed < 0.2
    assert tts.is_speaking is False
    assert stopped_flag.wait(timeout=1.0)
    assert states[0] is True
    assert states[-1] is False


def test_edge_failure_falls_back_to_sapi_unless_cancelled() -> None:
    fallback_called: list[str] = []
    errors: list[str] = []
    tts = LocalTTS(VoiceConfig(tts_enabled=True, tts_engine="edge_neural"))

    def _fail_edge(*args):
        raise RuntimeError("network offline")

    def _fake_sapi(text, *args):
        fallback_called.append(text)

    tts._speak_edge = _fail_edge  # type: ignore[method-assign]
    tts._speak_sapi = _fake_sapi  # type: ignore[method-assign]

    tts.speak("Hello fallback", on_error=errors.append)
    deadline = time.monotonic() + 1.0
    while not fallback_called and time.monotonic() < deadline:
        time.sleep(0.02)
    assert fallback_called == ["Hello fallback"]
    assert errors and "falling back" in errors[0].lower()


def test_popup_and_tray_stop_voice_controls() -> None:
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow
    from omnipilot.ui.tray import OmniTray

    app = QApplication.instance() or QApplication([])
    popup = PopupWindow(["Ollama"], "Ollama")
    tray = OmniTray(["Ollama"], "Ollama")
    assert popup.stop_voice_btn.isHidden() is False
    assert popup.stop_voice_btn.isEnabled() is False
    assert popup.stop_voice_btn.property("speaking") == "false"
    assert tray._act_stop_voice is not None
    assert tray._act_stop_voice.isEnabled() is False

    popup.set_speaking(True)
    tray.set_speaking(True)
    assert popup.stop_voice_btn.isHidden() is False
    assert popup.stop_voice_btn.isEnabled() is True
    assert popup.stop_voice_btn.property("speaking") == "true"
    assert tray._act_stop_voice.isEnabled() is True

    clicked: list[bool] = []
    popup.stop_voice_requested.connect(lambda: clicked.append(True))
    popup.stop_voice_btn.click()
    assert clicked == [True]

    popup.set_speaking(False)
    tray.set_speaking(False)
    assert popup.stop_voice_btn.isHidden() is False
    assert popup.stop_voice_btn.isEnabled() is False
    assert popup.stop_voice_btn.property("speaking") == "false"
    assert tray._act_stop_voice.isEnabled() is False
    popup.close()
    del app
