"""Local microphone recording + faster-whisper speech-to-text with safe CPU fallback."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from typing import Any, Callable

from omnipilot.config import VoiceConfig

WHISPER_TARGET_RATE = 16000


def _silence_hf_noise() -> None:
    os.environ.setdefault("HF_HUB_VERBOSITY", "error")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    logging.getLogger("huggingface_hub").setLevel(logging.ERROR)


def _is_cuda_library_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in ("cublas", "cudnn", "cuda", "libnv", "gpu"))


def _cuda_runtime_available() -> bool:
    """Fast check so device='auto' won't try CUDA when cuBLAS DLLs aren't installed."""
    if sys.platform != "win32":
        return True
    try:
        ctypes.WinDLL("cublas64_12.dll")
        return True
    except OSError:
        return False


def list_input_devices() -> list[tuple[int, str]]:
    """Return deduplicated (device_index, display_name) pairs for audio input microphones."""
    try:
        import sounddevice as sd

        seen: set[str] = set()
        out: list[tuple[int, str]] = []
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) <= 0:
                continue
            name = str(dev.get("name", "")).strip()
            if not name or name in seen:
                continue
            if name.lower().startswith(("microsoft sound mapper", "primary sound capture")):
                continue
            seen.add(name)
            out.append((idx, name))
        return out
    except Exception:
        return []


def _resolve_input_device(device_query: str) -> tuple[int | None, int]:
    """Return (sounddevice_index_or_None, native_sample_rate)."""
    try:
        import sounddevice as sd

        if device_query:
            q = device_query.lower().strip()
            for idx, dev in enumerate(sd.query_devices()):
                if dev.get("max_input_channels", 0) > 0 and q in str(dev.get("name", "")).lower():
                    sr = int(round(float(dev.get("default_samplerate", WHISPER_TARGET_RATE))))
                    return idx, sr

        default_in = sd.default.device[0] if sd.default.device is not None else None
        if default_in is not None and default_in >= 0:
            info = sd.query_devices(default_in)
            sr = int(round(float(info.get("default_samplerate", WHISPER_TARGET_RATE))))
            return int(default_in), sr
    except Exception:
        pass
    return None, WHISPER_TARGET_RATE


def _resample_to_16k(audio: Any, src_rate: int) -> Any:
    import numpy as np

    if src_rate == WHISPER_TARGET_RATE or len(audio) == 0:
        return audio.astype(np.float32, copy=False)
    duration = len(audio) / float(src_rate)
    target_len = max(1, int(round(duration * WHISPER_TARGET_RATE)))
    x_old = np.linspace(0.0, 1.0, num=len(audio), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
    return np.interp(x_new, x_old, audio).astype(np.float32)


def _prepare_audio_for_whisper(audio: Any, src_rate: int, max_seconds: int) -> tuple[Any, str | None]:
    import numpy as np

    audio = _resample_to_16k(audio, src_rate)
    max_samples = WHISPER_TARGET_RATE * max(5, max_seconds)
    if len(audio) > max_samples:
        audio = audio[:max_samples]

    if len(audio) < int(WHISPER_TARGET_RATE * 0.25):
        return audio, "Recording too short."

    # Remove DC offset and gently normalize quiet microphones so Whisper catches opening words.
    audio = audio - float(np.mean(audio))
    peak = float(np.max(np.abs(audio)))
    if peak < 0.002:
        return audio, "Microphone sounded silent — check your selected mic in Settings → Voice."
    if peak < 0.5:
        gain = min(0.85 / peak, 15.0)
        audio = np.clip(audio * gain, -1.0, 1.0).astype(np.float32)

    # Pad 0.15s of silence on both ends so first/last syllables are never clipped.
    pad = np.zeros(int(WHISPER_TARGET_RATE * 0.15), dtype=np.float32)
    audio = np.concatenate([pad, audio, pad])
    return audio, None


class LocalWhisperSTT:
    """Lazy-loading local Whisper transcriber with same-thread mic capture and safe CPU fallback."""

    def __init__(self, config: VoiceConfig) -> None:
        self.config = config
        self._model: Any = None
        self._model_key: tuple[str, str, str] | None = None
        self._model_lock = threading.Lock()
        self._audio_lock = threading.Lock()
        self._recording = False
        self._frames: list[Any] = []
        self._stream: Any = None
        self._active_sample_rate = WHISPER_TARGET_RATE

    @property
    def is_recording(self) -> bool:
        return self._recording

    @staticmethod
    def check_dependencies() -> tuple[bool, str]:
        missing = []
        for mod in ("faster_whisper", "sounddevice", "numpy"):
            try:
                __import__(mod)
            except ImportError:
                missing.append(mod.replace("_", "-"))
        if missing:
            return False, f"Missing voice packages: {', '.join(missing)}. Install with: pip install {' '.join(missing)}"
        return True, "Ready"

    def _effective_device(self) -> tuple[str, str]:
        req = (self.config.whisper_device or "cpu").strip().lower()
        compute = (self.config.whisper_compute_type or "int8").strip()
        if req == "auto":
            return ("cuda", compute) if _cuda_runtime_available() else ("cpu", "int8")
        if req == "cuda" and not _cuda_runtime_available():
            return "cpu", "int8"
        return req, compute

    def _load_model(
        self,
        device: str,
        compute_type: str,
        on_status: Callable[[str], None] | None = None,
    ) -> Any:
        key = (self.config.whisper_model, device, compute_type)
        with self._model_lock:
            if self._model is not None and self._model_key == key:
                return self._model
            if on_status:
                on_status(f"Loading Whisper '{self.config.whisper_model}' ({device})...")
            _silence_hf_noise()
            from faster_whisper import WhisperModel

            self._model = WhisperModel(
                self.config.whisper_model,
                device=device,
                compute_type=compute_type,
            )
            self._model_key = key
            return self._model

    def _run_transcribe(self, model: Any, audio: Any) -> str:
        segments, _info = model.transcribe(
            audio,
            language=self.config.language or None,
            vad_filter=bool(self.config.vad_filter),
            beam_size=1,
            condition_on_previous_text=False,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()

    def start_recording(self) -> tuple[bool, str]:
        ok, msg = self.check_dependencies()
        if not ok:
            return False, msg
        if self._recording:
            return True, "Already recording."

        import sounddevice as sd

        dev_index, native_sr = _resolve_input_device(self.config.input_device)
        with self._audio_lock:
            self._frames = []
            self._active_sample_rate = native_sr
            self._recording = True

        def _callback(indata: Any, _frames_count: int, _time_info: Any, _status: Any) -> None:
            if self._recording:
                with self._audio_lock:
                    self._frames.append(indata.copy())

        try:
            self._stream = sd.InputStream(
                device=dev_index,
                samplerate=native_sr,
                channels=1,
                dtype="float32",
                blocksize=1024,
                callback=_callback,
            )
            self._stream.start()
            dev_label = self.config.input_device or "default mic"
            return True, f"Listening ({dev_label}) — speak now, click Stop when done"
        except Exception as exc:
            self._recording = False
            self._stream = None
            return False, f"Microphone error: {exc}"

    def stop_recording(self) -> tuple[Any | None, int, str]:
        """Stop & close the mic stream on the same thread that opened it (avoids PortAudio deadlocks)."""
        if not self._recording:
            return None, WHISPER_TARGET_RATE, "Not recording."

        self._recording = False
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

        with self._audio_lock:
            frames = list(self._frames)
            self._frames = []
            sr = self._active_sample_rate

        if not frames:
            return None, sr, "No audio captured."

        import numpy as np

        audio = np.concatenate(frames, axis=0).flatten().astype(np.float32)
        return audio, sr, ""

    def transcribe_audio(
        self,
        raw_audio: Any,
        sample_rate: int,
        on_status: Callable[[str], None] | None = None,
    ) -> tuple[bool, str]:
        """Resample, normalize, and transcribe a captured audio buffer (safe on worker thread)."""
        audio, err = _prepare_audio_for_whisper(raw_audio, sample_rate, self.config.max_record_seconds)
        if err:
            return False, err

        device, compute_type = self._effective_device()
        try:
            model = self._load_model(device, compute_type, on_status=on_status)
            if on_status:
                on_status(f"Transcribing ({device})...")
            text = self._run_transcribe(model, audio)
        except Exception as exc:
            if device != "cpu" and _is_cuda_library_error(exc):
                if on_status:
                    on_status("CUDA DLLs missing — switching to CPU Whisper...")
                try:
                    with self._model_lock:
                        self._model = None
                        self._model_key = None
                    model = self._load_model("cpu", "int8", on_status=on_status)
                    if on_status:
                        on_status("Transcribing (cpu)...")
                    text = self._run_transcribe(model, audio)
                except Exception as cpu_exc:
                    return False, f"Transcription failed on CPU fallback: {cpu_exc}"
            else:
                return False, f"Transcription failed: {exc}"

        if not text:
            return False, "Did not catch any speech."
        return True, text

    def stop_and_transcribe(self, on_status: Callable[[str], None] | None = None) -> tuple[bool, str]:
        raw_audio, sr, err = self.stop_recording()
        if raw_audio is None:
            return False, err
        return self.transcribe_audio(raw_audio, sr, on_status=on_status)

    def cancel_recording(self) -> None:
        self._recording = False
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        with self._audio_lock:
            self._frames = []
