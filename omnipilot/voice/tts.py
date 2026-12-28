"""Optional local text-to-speech via Windows SAPI (pyttsx3)."""

from __future__ import annotations

import queue
import threading

from omnipilot.config import VoiceConfig


class LocalTTS:
    """Speaks assistant responses asynchronously on a dedicated background thread."""

    def __init__(self, config: VoiceConfig) -> None:
        self.config = config
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, daemon=True, name="omnipilot-tts")
            self._thread.start()

    def speak(self, text: str) -> None:
        if not self.config.tts_enabled:
            return
        cleaned = (text or "").strip()
        if not cleaned:
            return
        self._ensure_worker()
        self._queue.put(cleaned[:600])

    def stop(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._queue.put(None)

    def _run(self) -> None:
        try:
            import pyttsx3
        except ImportError:
            return

        engine = None
        try:
            engine = pyttsx3.init()
        except Exception:
            return

        while True:
            item = self._queue.get()
            if item is None:
                continue
            try:
                engine.setProperty("rate", int(self.config.tts_rate))
                engine.setProperty("volume", float(self.config.tts_volume))
                engine.say(item)
                engine.runAndWait()
            except Exception:
                pass
