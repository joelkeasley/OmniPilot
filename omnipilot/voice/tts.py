"""Realistic neural text-to-speech (Microsoft Edge Neural) with offline SAPI fallback and instant stop."""

from __future__ import annotations

import asyncio
import io
import re
import sys
import threading
from typing import Callable

from omnipilot.config import VoiceConfig

# All voices below were live-verified against Microsoft Edge Neural TTS.
NEURAL_VOICES: list[tuple[str, str]] = [
    ("en-US-AndrewNeural", "Andrew — US Male (Warm, Natural)"),
    ("en-US-AvaNeural", "Ava — US Female (Warm, Natural)"),
    ("en-US-BrianNeural", "Brian — US Male (Casual, Natural)"),
    ("en-US-EmmaNeural", "Emma — US Female (Expressive, Natural)"),
    ("en-US-AriaNeural", "Aria — US Female (Conversational)"),
    ("en-US-JennyNeural", "Jenny — US Female (Friendly)"),
    ("en-US-GuyNeural", "Guy — US Male (Clear, Crisp)"),
    ("en-GB-RyanNeural", "Ryan — UK Male (Natural)"),
    ("en-GB-SoniaNeural", "Sonia — UK Female (Natural)"),
    ("en-AU-NatashaNeural", "Natasha — AU Female (Natural)"),
]

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_INLINE_RE = re.compile(r"[`*_~]+")
_MD_HEADING_RE = re.compile(r"(?m)^\s{0,3}(?:#{1,6}|>+|\-\s+|\*\s+)\s*")
_WHITESPACE_RE = re.compile(r"\s+")

_SVSF_ASYNC = 1
_SVSF_PURGE_BEFORE_SPEAK = 2


def clean_text_for_speech(text: str, max_chars: int = 2000) -> str:
    """Strip markdown, code blocks, and raw URLs so replies sound natural when spoken."""
    cleaned = text or ""
    cleaned = _FENCED_CODE_RE.sub(" Code block omitted. ", cleaned)
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub("", cleaned)
    cleaned = _MD_HEADING_RE.sub("", cleaned)
    cleaned = _MD_INLINE_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        cutoff = cleaned[:max_chars]
        # Prefer ending on a sentence boundary instead of mid-word.
        last_end = max(cutoff.rfind(". "), cutoff.rfind("! "), cutoff.rfind("? "))
        if last_end >= max_chars // 2:
            cleaned = cutoff[: last_end + 1].strip()
        else:
            last_space = cutoff.rfind(" ")
            cleaned = (cutoff[:last_space] if last_space > 0 else cutoff).strip()
    return cleaned


def wpm_to_edge_rate(wpm: int) -> str:
    """Convert words-per-minute setting (baseline 185) to Edge TTS percentage string."""
    pct = round((int(wpm) - 185) / 185.0 * 100.0)
    pct = max(-50, min(75, pct))
    return f"{pct:+d}%"


def decode_mp3_to_pcm(mp3_bytes: bytes, target_rate: int = 24000):
    """Decode MP3 bytes into a mono float32 numpy array using bundled PyAV."""
    import av
    import numpy as np

    container = av.open(io.BytesIO(mp3_bytes), format="mp3")
    try:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=target_rate)
        chunks: list[np.ndarray] = []
        for frame in container.decode(audio=0):
            for out_frame in resampler.resample(frame):
                chunks.append(out_frame.to_ndarray().reshape(-1))
        for out_frame in resampler.resample(None):
            chunks.append(out_frame.to_ndarray().reshape(-1))
    finally:
        container.close()

    if not chunks:
        return np.zeros(0, dtype=np.float32), target_rate
    return np.concatenate(chunks).astype(np.float32, copy=False), target_rate


def list_sapi_voices() -> list[tuple[str, str]]:
    """Return installed Windows SAPI voice (id, description) pairs safely."""
    if sys.platform != "win32":
        return []
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            tokens = speaker.GetVoices()
            result: list[tuple[str, str]] = []
            for idx in range(tokens.Count):
                tok = tokens.Item(idx)
                result.append((str(tok.Id), str(tok.GetDescription())))
            return result
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        return []


class LocalTTS:
    """Asynchronous neural/local TTS controller with immediate, deadlock-free cancellation."""

    def __init__(
        self,
        config: VoiceConfig,
        on_state_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.config = config
        self._on_state_change = on_state_change
        self._lock = threading.Lock()
        self._generation = 0
        self._cancel_event = threading.Event()
        self._speaking = False

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def _set_speaking(self, speaking: bool) -> None:
        changed = False
        with self._lock:
            if self._speaking != speaking:
                self._speaking = speaking
                changed = True
        if changed and self._on_state_change is not None:
            try:
                self._on_state_change(speaking)
            except Exception:
                pass

    def speak(
        self,
        text: str,
        *,
        preview: bool = False,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        if not preview and not self.config.tts_enabled:
            return
        max_chars = int(getattr(self.config, "tts_max_chars", 2000) or 2000)
        cleaned = clean_text_for_speech(text, max_chars=max_chars)
        if not cleaned:
            return

        # Cancel any prior utterance before starting the new one.
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._cancel_event.set()
            cancel_event = threading.Event()
            self._cancel_event = cancel_event

        engine = str(getattr(self.config, "tts_engine", "edge_neural") or "edge_neural")
        voice = str(getattr(self.config, "tts_voice", "en-US-AndrewNeural") or "en-US-AndrewNeural")
        rate = int(getattr(self.config, "tts_rate", 185) or 185)
        volume = max(0.0, min(1.0, float(getattr(self.config, "tts_volume", 0.9))))

        self._set_speaking(True)

        def _worker() -> None:
            try:
                if engine == "edge_neural":
                    try:
                        self._speak_edge(cleaned, voice, rate, volume, cancel_event)
                    except Exception as exc:
                        if cancel_event.is_set():
                            return
                        if on_error is not None:
                            on_error(f"Neural voice unavailable ({exc}); falling back to Windows SAPI.")
                        self._speak_sapi(cleaned, "", rate, volume, cancel_event)
                else:
                    self._speak_sapi(cleaned, voice, rate, volume, cancel_event)
            except Exception as exc:
                if not cancel_event.is_set() and on_error is not None:
                    on_error(str(exc))
            finally:
                with self._lock:
                    if self._generation == gen:
                        is_current = True
                    else:
                        is_current = False
                if is_current:
                    self._set_speaking(False)

        threading.Thread(target=_worker, daemon=True, name="omnipilot-tts").start()

    def stop(self) -> None:
        """Immediately stop synthesis or playback without cross-thread PortAudio races."""
        with self._lock:
            self._generation += 1
            self._cancel_event.set()
        self._set_speaking(False)

    def _speak_edge(
        self,
        text: str,
        voice: str,
        rate_wpm: int,
        volume: float,
        cancel_event: threading.Event,
    ) -> None:
        import edge_tts

        rate_str = wpm_to_edge_rate(rate_wpm)

        async def _synthesize() -> bytes:
            comm = edge_tts.Communicate(
                text,
                voice=voice,
                rate=rate_str,
                connect_timeout=10,
                receive_timeout=45,
                max_retries=2,
                retry_delay=0.8,
            )
            audio_parts: list[bytes] = []
            async for chunk in comm.stream():
                if cancel_event.is_set():
                    return b""
                if chunk.get("type") == "audio" and chunk.get("data"):
                    audio_parts.append(chunk["data"])
            return b"".join(audio_parts)

        mp3_bytes = asyncio.run(_synthesize())
        if cancel_event.is_set() or not mp3_bytes:
            return

        samples, sample_rate = decode_mp3_to_pcm(mp3_bytes, target_rate=24000)
        if cancel_event.is_set() or samples.size == 0:
            return

        if volume < 0.999:
            samples = samples * volume

        self._play_pcm(samples, sample_rate, cancel_event)

    def _play_pcm(self, samples, sample_rate: int, cancel_event: threading.Event) -> None:
        """Stream float32 mono PCM on the worker thread in ~50ms chunks for instant cutoff."""
        import numpy as np
        import sounddevice as sd

        chunk_frames = max(256, int(sample_rate * 0.05))
        data = np.asarray(samples, dtype=np.float32).reshape(-1, 1)
        pos = 0
        total = data.shape[0]

        stream = sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32")
        try:
            stream.start()
            while pos < total and not cancel_event.is_set():
                end = min(total, pos + chunk_frames)
                stream.write(data[pos:end])
                pos = end
            if cancel_event.is_set():
                stream.abort()
        finally:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def _speak_sapi(
        self,
        text: str,
        voice_id: str,
        rate_wpm: int,
        volume: float,
        cancel_event: threading.Event,
    ) -> None:
        """Offline Windows SAPI5 playback using async flags so Stop cuts off mid-sentence."""
        if sys.platform != "win32":
            return
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        speaker = None
        try:
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            speaker.Volume = max(0, min(100, int(round(volume * 100))))
            # Map WPM (100..320, baseline 185) to SAPI Rate (-10..10).
            sapi_rate = max(-10, min(10, round((rate_wpm - 185) / 18.0)))
            speaker.Rate = sapi_rate
            if voice_id and not voice_id.endswith("Neural"):
                try:
                    tokens = speaker.GetVoices()
                    for idx in range(tokens.Count):
                        tok = tokens.Item(idx)
                        if str(tok.Id) == voice_id:
                            speaker.Voice = tok
                            break
                except Exception:
                    pass

            if cancel_event.is_set():
                return
            speaker.Speak(text, _SVSF_ASYNC | _SVSF_PURGE_BEFORE_SPEAK)
            while not cancel_event.is_set():
                if speaker.WaitUntilDone(80):
                    break
            if cancel_event.is_set():
                try:
                    speaker.Speak("", _SVSF_ASYNC | _SVSF_PURGE_BEFORE_SPEAK)
                except Exception:
                    pass
        finally:
            pythoncom.CoUninitialize()
