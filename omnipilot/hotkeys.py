"""Global Windows hotkey listener using Win32 RegisterHotKey (no admin required)."""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Callable

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MOD_MAP = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
}

_VK_MAP: dict[str, int] = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "`": 0xC0,
    "tilde": 0xC0,
    "/": 0xBF,
    ";": 0xBA,
    "'": 0xDE,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    "-": 0xBD,
    "=": 0xBB,
    ",": 0xBC,
    ".": 0xBE,
}
for _i in range(1, 13):
    _VK_MAP[f"f{_i}"] = 0x6F + _i


def parse_hotkey(spec: str) -> tuple[int, int]:
    """Parse a human-readable hotkey like 'Ctrl+Shift+Space' into (modifiers, vk)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts:
        raise ValueError("Empty hotkey specification.")

    mods = MOD_NOREPEAT
    vk: int | None = None
    for part in parts:
        if part in _MOD_MAP:
            mods |= _MOD_MAP[part]
        elif part in _VK_MAP:
            vk = _VK_MAP[part]
        elif len(part) == 1 and ("a" <= part <= "z" or "0" <= part <= "9"):
            vk = ord(part.upper())
        else:
            raise ValueError(f"Unrecognized key token: '{part}' in '{spec}'")

    if vk is None:
        raise ValueError(f"Hotkey '{spec}' must include a non-modifier key.")
    return mods, vk


# Windows does not provide a public API to identify which third-party process owns an arbitrary
# RegisterHotKey binding, so we pair live registration probing with common known owners.
KNOWN_HOTKEY_CONFLICTS: dict[str, str] = {
    "win+shift+s": "Windows Snipping Tool (Screen capture)",
    "win+space": "Windows Keyboard Layout / Language Switcher",
    "win+v": "Windows Clipboard History",
    "win+d": "Windows Show Desktop",
    "win+e": "Windows File Explorer",
    "win+l": "Windows Lock Screen",
    "win+r": "Windows Run Dialog",
    "win+tab": "Windows Task View",
    "ctrl+space": "Windows IME / Input Switcher (or IDE autocomplete)",
    "alt+space": "Windows Window Menu (or PowerToys Run / Spotlight apps)",
    "alt+tab": "Windows Task Switcher",
    "alt+f4": "Windows Close Active Window",
    "ctrl+shift+esc": "Windows Task Manager",
    "ctrl+shift+s": "Often used by browsers / editors for Save As or Save All",
    "ctrl+alt+del": "Windows Security Screen (reserved by OS)",
    "win+g": "Xbox Game Bar",
    "alt+z": "NVIDIA GeForce Overlay / AMD Adrenalin",
}


def split_hotkey(spec: str) -> tuple[str, str]:
    """Split a hotkey string like 'Win+Ctrl+Space' into (modifier_combo, key_token)."""
    parts = [p.strip() for p in (spec or "").split("+") if p.strip()]
    if not parts:
        return "Ctrl", "Space"
    mod_names = {"ctrl", "control", "alt", "shift", "win", "super", "meta"}
    mods: list[str] = []
    key = "Space"
    for p in parts:
        if p.lower() in mod_names:
            norm = {"control": "Ctrl", "super": "Win", "meta": "Win"}.get(p.lower(), p.capitalize())
            if norm not in mods:
                mods.append(norm)
        else:
            key = "Space" if p.lower() == "space" else (p.upper() if len(p) == 1 else p.capitalize())
    # Canonical modifier ordering matching our dropdown options.
    order = {"Win": 0, "Ctrl": 1, "Alt": 2, "Shift": 3}
    mods.sort(key=lambda m: order.get(m, 9))
    return ("+".join(mods) if mods else "Ctrl"), key


def guess_hotkey_owner(spec: str) -> str:
    """Return the likely Windows/common app owner for a hotkey combination, if known."""
    mods, key = split_hotkey(spec)
    normalized = f"{mods}+{key}".lower()
    if normalized in KNOWN_HOTKEY_CONFLICTS:
        return KNOWN_HOTKEY_CONFLICTS[normalized]
    # Also check alternate modifier orderings from raw input.
    raw_norm = "+".join(sorted(p.strip().lower() for p in spec.split("+") if p.strip()))
    for known, owner in KNOWN_HOTKEY_CONFLICTS.items():
        if "+".join(sorted(known.split("+"))) == raw_norm:
            return owner
    return ""


def check_hotkey_availability(spec: str, ignore_specs: set[str] | None = None) -> tuple[bool, str]:
    """Test-register a global hotkey on Windows and report availability + likely conflicting app."""
    try:
        mods, vk = parse_hotkey(spec)
    except ValueError as exc:
        return False, str(exc)

    norm = "+".join(sorted(p.strip().lower() for p in spec.split("+") if p.strip()))
    ignored = {
        "+".join(sorted(p.strip().lower() for p in s.split("+") if p.strip()))
        for s in (ignore_specs or set())
    }
    if norm in ignored:
        return True, "Currently registered by OmniPilot"

    known = guess_hotkey_owner(spec)
    if sys.platform != "win32":
        return True, f"Valid hotkey ({known})" if known else "Valid hotkey"

    user32 = ctypes.windll.user32
    test_id = 0x7F00
    ok = bool(user32.RegisterHotKey(None, test_id, mods, vk))
    if ok:
        user32.UnregisterHotKey(None, test_id)
        if known:
            return True, f"Available globally (note: {known} may also react inside focused apps)"
        return True, "Available"

    if known:
        return False, f"In use — likely {known}"
    return (
        False,
        "In use by another app (Windows doesn't expose which exact process owns a global hotkey; "
        "common culprits: PowerToys, Discord, Steam, NVIDIA/AMD overlay, ShareX, or IME)",
    )


class GlobalHotkeyManager:
    """Registers and listens for global Windows hotkeys on a background thread."""

    def __init__(self) -> None:
        self._callbacks: dict[int, tuple[str, Callable[[], None]]] = {}
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self.registration_errors: dict[str, str] = {}
        self._next_id = 1

    def register(self, spec: str, callback: Callable[[], None]) -> None:
        hk_id = self._next_id
        self._next_id += 1
        self._callbacks[hk_id] = (spec, callback)

    def clear(self) -> None:
        self.stop()
        self._callbacks.clear()
        self.registration_errors.clear()

    def start(self) -> None:
        if sys.platform != "win32" or not self._callbacks:
            return
        self.stop()
        self._ready.clear()
        self.registration_errors.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="omnipilot-hotkeys")
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        if sys.platform == "win32" and self._thread_id is not None:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        self._thread_id = None

    def _loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        registered_ids: list[int] = []
        for hk_id, (spec, _cb) in self._callbacks.items():
            try:
                mods, vk = parse_hotkey(spec)
                ok = user32.RegisterHotKey(None, hk_id, mods, vk)
                if ok:
                    registered_ids.append(hk_id)
                else:
                    self.registration_errors[spec] = "Already in use by another application."
            except ValueError as exc:
                self.registration_errors[spec] = str(exc)

        self._ready.set()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    entry = self._callbacks.get(int(msg.wParam))
                    if entry is not None:
                        try:
                            entry[1]()
                        except Exception:
                            pass
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for hk_id in registered_ids:
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
