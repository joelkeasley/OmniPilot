"""Mouse and keyboard automation tools with Win32 multi-monitor precision and clipboard-safe typing."""

from __future__ import annotations

import ctypes
import sys
import time

from omnipilot.safety import RiskLevel
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec
from omnipilot.tools.vision import ensure_dpi_awareness, get_last_screenshot_transform

_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "windows": "win",
    "super": "win",
    "meta": "win",
    "cmd": "win",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "page_up": "pageup",
    "page_down": "pagedown",
}


def _get_pyautogui():
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.05
    return pyautogui


def _resolve_coords(x: int, y: int, from_screenshot: bool) -> tuple[int, int, str]:
    if from_screenshot:
        transform = get_last_screenshot_transform()
        if transform is None:
            return int(x), int(y), "no prior screenshot transform; used raw coords"
        sx, sy = transform.to_screen(x, y)
        return sx, sy, f"mapped image ({x}, {y}) -> screen ({sx}, {sy})"
    return int(x), int(y), f"screen ({int(x)}, {int(y)})"


def _win32_move_and_click(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
    """Use Win32 SetCursorPos + mouse_event so negative-X multi-monitor coordinates never glitch."""
    ensure_dpi_awareness()
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.03)

    flags = {
        "left": (0x0002, 0x0004),
        "right": (0x0008, 0x0010),
        "middle": (0x0020, 0x0040),
    }
    down, up = flags.get(button.lower(), flags["left"])
    for _ in range(max(1, int(clicks))):
        user32.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.025)
        user32.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.05)


def mouse_click(
    x: int,
    y: int,
    button: str = "left",
    clicks: int = 1,
    from_screenshot: bool = False,
) -> ToolResult:
    sx, sy, note = _resolve_coords(x, y, from_screenshot)
    if sys.platform == "win32":
        try:
            _win32_move_and_click(sx, sy, button=button, clicks=clicks)
            return ToolResult(ok=True, data=f"Clicked {note} button={button} clicks={clicks}.")
        except Exception as exc:
            return ToolResult(ok=False, error=f"Win32 mouse click failed: {exc}")
    try:
        pag = _get_pyautogui()
        pag.click(x=sx, y=sy, button=button, clicks=int(clicks))
        return ToolResult(ok=True, data=f"Clicked {note} button={button} clicks={clicks}.")
    except ImportError:
        return ToolResult(ok=False, error="pyautogui is not installed.")


def mouse_move(x: int, y: int, duration: float = 0.0, from_screenshot: bool = False) -> ToolResult:
    sx, sy, note = _resolve_coords(x, y, from_screenshot)
    if sys.platform == "win32":
        try:
            ensure_dpi_awareness()
            ctypes.windll.user32.SetCursorPos(sx, sy)
            return ToolResult(ok=True, data=f"Moved mouse to {note}.")
        except Exception as exc:
            return ToolResult(ok=False, error=f"Win32 mouse move failed: {exc}")
    try:
        pag = _get_pyautogui()
        pag.moveTo(sx, sy, duration=float(duration))
        return ToolResult(ok=True, data=f"Moved mouse to {note}.")
    except ImportError:
        return ToolResult(ok=False, error="pyautogui is not installed.")


def mouse_scroll(amount: int) -> ToolResult:
    try:
        pag = _get_pyautogui()
        pag.scroll(int(amount))
        return ToolResult(ok=True, data=f"Scrolled by {amount}.")
    except ImportError:
        return ToolResult(ok=False, error="pyautogui is not installed.")


def _paste_via_clipboard(text: str) -> bool:
    """Fast, reliable paste that avoids dropped characters, unicode issues, and accidental hotkeys."""
    try:
        import pyperclip
    except ImportError:
        return False
    pag = _get_pyautogui()
    previous: str | None = None
    try:
        previous = pyperclip.paste()
    except Exception:
        previous = None
    pyperclip.copy(text)
    time.sleep(0.05)
    pag.hotkey("ctrl", "v")
    time.sleep(0.08)
    if previous is not None:
        try:
            pyperclip.copy(previous)
        except Exception:
            pass
    return True


def type_text(
    text: str,
    press_enter: bool = False,
    window_title: str = "",
    use_clipboard: bool = True,
) -> ToolResult:
    if window_title:
        from omnipilot.tools.apps_windows import focus_window

        res = focus_window(window_title)
        if not res.ok:
            return ToolResult(ok=False, error=f"Could not focus '{window_title}' before typing: {res.error}")
        time.sleep(0.2)

    try:
        pag = _get_pyautogui()
        should_paste = use_clipboard and (len(text) > 25 or "\n" in text or not text.isascii())
        pasted = False
        if should_paste:
            pasted = _paste_via_clipboard(text)

        if not pasted:
            pag.write(text, interval=0.01)

        if press_enter:
            # Give search popups / Quick Switchers (e.g. Discord Ctrl+K, VS Code Ctrl+P, Start Menu)
            # time to filter and highlight the top result before hitting Enter.
            time.sleep(0.35)
            pag.press("enter")
            time.sleep(0.25)

        method = "pasted" if pasted else "typed"
        suffix = " + Enter." if press_enter else "."
        return ToolResult(ok=True, data=f"{method.capitalize()} {len(text)} characters{suffix}")
    except ImportError:
        return ToolResult(ok=False, error="pyautogui is not installed.")


def press_hotkey(keys: list[str], window_title: str = "") -> ToolResult:
    if window_title:
        from omnipilot.tools.apps_windows import focus_window

        res = focus_window(window_title)
        if not res.ok:
            return ToolResult(ok=False, error=f"Could not focus '{window_title}': {res.error}")
        time.sleep(0.15)
    try:
        pag = _get_pyautogui()
        cleaned = []
        for k in keys:
            tok = k.strip().lower()
            if not tok:
                continue
            cleaned.append(_KEY_ALIASES.get(tok, tok))
        if not cleaned:
            return ToolResult(ok=False, error="No keys specified.")
        pag.hotkey(*cleaned)
        return ToolResult(ok=True, data=f"Pressed hotkey: {'+'.join(cleaned)}.")
    except ImportError:
        return ToolResult(ok=False, error="pyautogui is not installed.")


def register_input_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="mouse_click",
            description=(
                "Click the mouse. When clicking something seen in take_screenshot, set "
                "from_screenshot=true and pass the pixel coordinates directly from the image."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                    "clicks": {"type": "integer", "default": 1},
                    "from_screenshot": {
                        "type": "boolean",
                        "description": "True if (x, y) are coordinates read from the latest take_screenshot image.",
                        "default": False,
                    },
                },
                "required": ["x", "y"],
            },
            handler=mouse_click,
            risk=RiskLevel.MEDIUM,
            category="input",
        )
    )
    registry.register(
        ToolSpec(
            name="mouse_move",
            description="Move the mouse cursor to (x, y). Avoid blind probing; prefer keyboard shortcuts or take_screenshot first.",
            parameters={
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "duration": {"type": "number", "default": 0.0},
                    "from_screenshot": {"type": "boolean", "default": False},
                },
                "required": ["x", "y"],
            },
            handler=mouse_move,
            risk=RiskLevel.LOW,
            category="input",
        )
    )
    registry.register(
        ToolSpec(
            name="mouse_scroll",
            description="Scroll vertically (positive = up, negative = down).",
            parameters={
                "type": "object",
                "properties": {"amount": {"type": "integer"}},
                "required": ["amount"],
            },
            handler=mouse_scroll,
            risk=RiskLevel.LOW,
            category="input",
        )
    )
    registry.register(
        ToolSpec(
            name="type_text",
            description=(
                "Type or paste text into the active window (or specify window_title to focus it first). "
                "Long/multiline text is pasted instantly via clipboard so it never drops characters."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "press_enter": {"type": "boolean", "default": False},
                    "window_title": {
                        "type": "string",
                        "description": "Optional window title to focus before typing (e.g. 'Notepad', 'Discord').",
                        "default": "",
                    },
                    "use_clipboard": {"type": "boolean", "default": True},
                },
                "required": ["text"],
            },
            handler=type_text,
            risk=RiskLevel.MEDIUM,
            category="input",
        )
    )
    registry.register(
        ToolSpec(
            name="press_hotkey",
            description=(
                "Press a keyboard shortcut combo such as ['ctrl', 'k'], ['ctrl', 'c'], ['alt', 'tab'], or ['enter']. "
                "Optionally pass window_title to focus that app first."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "keys": {"type": "array", "items": {"type": "string"}},
                    "window_title": {"type": "string", "default": ""},
                },
                "required": ["keys"],
            },
            handler=press_hotkey,
            risk=RiskLevel.MEDIUM,
            category="input",
        )
    )
