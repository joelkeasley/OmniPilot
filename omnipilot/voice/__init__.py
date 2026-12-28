"""Voice input/output package."""

from omnipilot.voice.stt import LocalWhisperSTT
from omnipilot.voice.tts import LocalTTS

__all__ = ["LocalWhisperSTT", "LocalTTS"]
