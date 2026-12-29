"""Windows application launching, robust Win32 window focus, and UI Automation tools."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time
from typing import Any

from omnipilot.safety import RiskLevel
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec
from omnipilot.tools.vision import ensure_dpi_awareness

APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "powershell": "powershell.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "vscode": "code",
    "vs code": "code",
    "code": "code",
    "spotify": "spotify:",
    "discord": "discord:",
}

_INTERACTIVE_UIA_TYPES = {
    "ButtonControl",
    "EditControl",
    "DocumentControl",
    "ListItemControl",
    "TreeItemControl",
    "MenuItemControl",
    "TabItemControl",
    "HyperlinkControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "ComboBoxControl",
    "TextControl",
}


def _find_windows_pywin32() -> list[dict[str, Any]]:
    import win32gui

    ensure_dpi_awareness()
    windows: list[dict[str, Any]] = []

    def enum_cb(hwnd: int, _extra: Any) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right - left < 50 or bottom - top < 50:
            return True
        windows.append(
            {
                "hwnd": hwnd,
                "title": title,
                "bounds": {"left": left, "top": top, "width": right - left, "height": bottom - top},
            }
        )
        return True

    win32gui.EnumWindows(enum_cb, None)
    return windows


def _match_window(title_query: str) -> dict[str, Any] | None:
    q = title_query.lower().strip()
    windows = _find_windows_pywin32()
    for w in windows:
        if w["title"].lower() == q:
            return w
    for w in windows:
        if q in w["title"].lower():
            return w
    return None


def _force_foreground(hwnd: int) -> None:
    """Safely bring a window to the foreground without AttachThreadInput deadlocks.

    AttachThreadInput can deadlock our worker thread and the Qt UI thread (or a busy target app)
    whenever the user clicks or holds mouse capture. Using ShowWindowAsync + AllowSetForegroundWindow
    + ALT-tap fallback avoids cross-thread input queue deadlocks completely.
    """
    import win32con
    import win32gui

    user32 = ctypes.windll.user32
    if not hwnd or not win32gui.IsWindow(hwnd):
        return

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindowAsync(hwnd, win32con.SW_RESTORE)
    else:
        win32gui.ShowWindowAsync(hwnd, win32con.SW_SHOW)

    fg_hwnd = win32gui.GetForegroundWindow()
    if fg_hwnd == hwnd:
        return

    try:
        user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
    except Exception:
        pass

    try:
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        # Windows fallback: tap ALT key briefly to unlock SetForegroundWindow without AttachThreadInput.
        try:
            user32.keybd_event(0x12, 0, 0, 0)
            time.sleep(0.01)
            user32.keybd_event(0x12, 0, 2, 0)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass


def launch_app(app_name: str, args: str = "") -> ToolResult:
    key = app_name.strip().lower()
    target = APP_ALIASES.get(key, app_name.strip())

    if sys.platform != "win32":
        return ToolResult(ok=False, error="launch_app is currently Windows-only.")

    # If the window is already open (e.g. Discord, Chrome, VS Code), focus it immediately instead of relaunching.
    try:
        existing = _match_window(key)
        if existing and key in ("discord", "spotify", "vscode", "vs code", "code", "task manager"):
            _force_foreground(existing["hwnd"])
            return ToolResult(ok=True, data=f"'{app_name}' was already open — focused '{existing['title']}'.")
    except Exception:
        pass

    try:
        before_hwnds = {w["hwnd"] for w in _find_windows_pywin32()}
    except Exception:
        before_hwnds = set()

    try:
        if target.endswith(":"):
            os.startfile(target)  # type: ignore[attr-defined]
        else:
            exe = shutil.which(target) or target
            cmd = f'"{exe}" {args}'.strip() if " " in exe else f"{exe} {args}".strip()
            subprocess.Popen(cmd, shell=True)
    except Exception as exc:
        try:
            os.startfile(target)  # type: ignore[attr-defined]
        except Exception:
            return ToolResult(ok=False, error=f"Could not launch '{app_name}': {exc}")

    # Briefly wait for the new window to appear and grab focus so immediate type_text lands inside it.
    deadline = time.time() + 2.5
    while time.time() < deadline:
        time.sleep(0.2)
        try:
            for w in _find_windows_pywin32():
                if w["hwnd"] not in before_hwnds and (
                    key in w["title"].lower() or "notepad" in key and "notepad" in w["title"].lower()
                ):
                    _force_foreground(w["hwnd"])
                    return ToolResult(ok=True, data=f"Launched and focused '{w['title']}'.")
        except Exception:
            break

    return ToolResult(ok=True, data=f"Launched '{app_name}' ({target}).")


def list_windows() -> ToolResult:
    if sys.platform != "win32":
        return ToolResult(ok=False, error="list_windows is currently Windows-only.")
    try:
        windows = _find_windows_pywin32()
        return ToolResult(ok=True, data=windows[:40])
    except ImportError:
        return ToolResult(ok=False, error="pywin32 is not installed. Run: pip install pywin32")


def focus_window(title: str) -> ToolResult:
    if sys.platform != "win32":
        return ToolResult(ok=False, error="focus_window is currently Windows-only.")
    try:
        match = _match_window(title)
        if not match:
            return ToolResult(ok=False, error=f"No visible window matching '{title}'.")
        _force_foreground(match["hwnd"])
        return ToolResult(ok=True, data=f"Focused window: {match['title']} (bounds={match['bounds']})")
    except ImportError:
        return ToolResult(ok=False, error="pywin32 is not installed.")
    except Exception as exc:
        return ToolResult(ok=False, error=f"Failed to focus '{title}': {exc}")


def window_action(title: str, action: str) -> ToolResult:
    if sys.platform != "win32":
        return ToolResult(ok=False, error="window_action is currently Windows-only.")
    try:
        import win32con
        import win32gui

        match = _match_window(title)
        if not match:
            return ToolResult(ok=False, error=f"No visible window matching '{title}'.")
        hwnd = match["hwnd"]
        act = action.lower().strip()
        if act == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        elif act == "maximize":
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        elif act == "restore":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        elif act == "close":
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        else:
            return ToolResult(ok=False, error="Action must be minimize, maximize, restore, or close.")
        return ToolResult(ok=True, data=f"Performed '{act}' on '{match['title']}'.")
    except ImportError:
        return ToolResult(ok=False, error="pywin32 is not installed.")


def ui_list_elements(window_title: str = "", max_depth: int = 10, max_items: int = 80) -> ToolResult:
    """Inspect accessible UI Automation elements of the active or named window."""
    if sys.platform != "win32":
        return ToolResult(ok=False, error="UI Automation is Windows-only.")
    try:
        import uiautomation as auto
    except ImportError:
        return ToolResult(ok=False, error="uiautomation is not installed. Run: pip install uiautomation")

    try:
        root = auto.GetForegroundControl()
        if window_title:
            target = auto.WindowControl(searchDepth=2, SubName=window_title)
            if target.Exists(maxSearchSeconds=1.5):
                root = target
            else:
                return ToolResult(ok=False, error=f"No UIA window matching '{window_title}'.")

        elements: list[dict[str, Any]] = []
        visited = 0

        def walk(ctrl: Any, depth: int) -> None:
            nonlocal visited
            if len(elements) >= max_items or depth > max_depth or visited > 600:
                return
            visited += 1
            try:
                name = (ctrl.Name or "").strip()
                ctype = ctrl.ControlTypeName
                if name and ctype in _INTERACTIVE_UIA_TYPES:
                    rect = ctrl.BoundingRectangle
                    if rect.right > rect.left and rect.bottom > rect.top:
                        elements.append(
                            {
                                "name": name[:80],
                                "type": ctype,
                                "center": [
                                    int((rect.left + rect.right) / 2),
                                    int((rect.top + rect.bottom) / 2),
                                ],
                            }
                        )
                for child in ctrl.GetChildren():
                    walk(child, depth + 1)
                    if len(elements) >= max_items or visited > 600:
                        return
            except Exception:
                return

        walk(root, 0)
        payload: dict[str, Any] = {"window": root.Name, "elements": elements}
        if len(elements) <= 2:
            payload["hint"] = (
                "This app exposes very few UI Automation controls (common for Electron/Discord/games). "
                "Do NOT call ui_list_elements again; use keyboard shortcuts (e.g. Discord Ctrl+K Quick Switcher) "
                "or call take_screenshot(window_title=...) and mouse_click(..., from_screenshot=true)."
            )
        return ToolResult(ok=True, data=payload)
    except Exception as exc:
        return ToolResult(ok=False, error=f"UI inspection failed: {exc}")


def _try_uia_background_invoke(ctrl: Any) -> str | None:
    """Try invoking a UIA control in the background without moving the mouse or stealing focus."""
    for pattern_name, method_name, label in (
        ("GetInvokePattern", "Invoke", "InvokePattern"),
        ("GetTogglePattern", "Toggle", "TogglePattern"),
        ("GetSelectionItemPattern", "Select", "SelectionItemPattern"),
        ("GetExpandCollapsePattern", "Expand", "ExpandCollapsePattern"),
        ("GetLegacyIAccessiblePattern", "DoDefaultAction", "LegacyIAccessible"),
    ):
        try:
            getter = getattr(ctrl, pattern_name, None)
            if getter is None:
                continue
            pat = getter()
            if pat is not None:
                getattr(pat, method_name)()
                return label
        except Exception:
            continue
    return None


def ui_invoke_element(name: str, window_title: str = "") -> ToolResult:
    """Invoke a UI control in the background via UI Automation (no mouse movement, no focus steal)."""
    if sys.platform != "win32":
        return ToolResult(ok=False, error="UI Automation is Windows-only.")
    try:
        import uiautomation as auto
    except ImportError:
        return ToolResult(ok=False, error="uiautomation is not installed.")

    try:
        root = auto.GetForegroundControl()
        if window_title:
            target_win = auto.WindowControl(searchDepth=2, SubName=window_title)
            if target_win.Exists(maxSearchSeconds=1.5):
                root = target_win
            else:
                return ToolResult(ok=False, error=f"Window '{window_title}' not found.")

        ctrl = root.Control(searchDepth=10, SubName=name)
        if not ctrl.Exists(maxSearchSeconds=1.5):
            return ToolResult(ok=False, error=f"Element '{name}' not found in '{root.Name}'.")

        via = _try_uia_background_invoke(ctrl)
        if via:
            return ToolResult(ok=True, data=f"Invoked '{ctrl.Name}' in background via {via}.")
        return ToolResult(
            ok=False,
            error=f"'{ctrl.Name}' does not expose a background invoke pattern; try ui_click_element or bg_click.",
        )
    except Exception as exc:
        return ToolResult(ok=False, error=f"Background invoke failed for '{name}': {exc}")


def bg_click(x: int, y: int, window_title: str, button: str = "left") -> ToolResult:
    """Send a background mouse click via Win32 PostMessage directly to a window (no cursor movement)."""
    if sys.platform != "win32":
        return ToolResult(ok=False, error="bg_click is currently Windows-only.")
    match = _match_window(window_title)
    if not match:
        return ToolResult(ok=False, error=f"No visible window matching '{window_title}'.")
    hwnd = match["hwnd"]
    try:
        import win32api
        import win32con
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return ToolResult(ok=False, error=f"Window '{window_title}' is no longer valid.")
        # Coordinates are relative to the target window's client area.
        lparam = win32api.MAKELONG(int(x), int(y))
        if button.lower() == "right":
            win32gui.PostMessage(hwnd, win32con.WM_RBUTTONDOWN, win32con.MK_RBUTTON, lparam)
            time.sleep(0.02)
            win32gui.PostMessage(hwnd, win32con.WM_RBUTTONUP, 0, lparam)
        else:
            win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
            time.sleep(0.02)
            win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)
        return ToolResult(ok=True, data=f"Sent background {button} click to '{match['title']}' at ({x}, {y}).")
    except Exception as exc:
        return ToolResult(ok=False, error=f"bg_click failed: {exc}")


def bg_send_text(text: str, window_title: str, press_enter: bool = False) -> ToolResult:
    """Send text to a window in the background via Win32 WM_CHAR (does not move cursor or steal focus)."""
    if sys.platform != "win32":
        return ToolResult(ok=False, error="bg_send_text is currently Windows-only.")
    match = _match_window(window_title)
    if not match:
        return ToolResult(ok=False, error=f"No visible window matching '{window_title}'.")
    hwnd = match["hwnd"]
    try:
        import win32con
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return ToolResult(ok=False, error=f"Window '{window_title}' is no longer valid.")

        # Target a child Edit/RichEdit control directly if present (e.g. Notepad).
        target_hwnd = hwnd
        edit_children: list[int] = []

        def _enum_child(ch: int, _extra: Any) -> bool:
            try:
                cls = (win32gui.GetClassName(ch) or "").lower()
                if any(k in cls for k in ("edit", "richedit", "scintilla")):
                    edit_children.append(ch)
            except Exception:
                pass
            return True

        try:
            win32gui.EnumChildWindows(hwnd, _enum_child, None)
        except Exception:
            pass
        if edit_children:
            target_hwnd = edit_children[0]

        for ch in text:
            if ch == "\n":
                win32gui.PostMessage(target_hwnd, win32con.WM_KEYDOWN, win32con.VK_RETURN, 0)
                win32gui.PostMessage(target_hwnd, win32con.WM_KEYUP, win32con.VK_RETURN, 0)
            else:
                win32gui.PostMessage(target_hwnd, win32con.WM_CHAR, ord(ch), 0)
        if press_enter:
            win32gui.PostMessage(target_hwnd, win32con.WM_KEYDOWN, win32con.VK_RETURN, 0)
            win32gui.PostMessage(target_hwnd, win32con.WM_KEYUP, win32con.VK_RETURN, 0)
        return ToolResult(
            ok=True,
            data=f"Sent {len(text)} chars in background to '{match['title']}'" + (" + Enter." if press_enter else "."),
        )
    except Exception as exc:
        return ToolResult(ok=False, error=f"bg_send_text failed: {exc}")


def ui_click_element(name: str, window_title: str = "") -> ToolResult:
    """Find and click a UI element by its accessible name (tries background invoke first)."""
    if sys.platform != "win32":
        return ToolResult(ok=False, error="UI Automation is Windows-only.")
    try:
        import uiautomation as auto
    except ImportError:
        return ToolResult(ok=False, error="uiautomation is not installed.")

    try:
        root = auto.GetForegroundControl()
        if window_title:
            target_win = auto.WindowControl(searchDepth=2, SubName=window_title)
            if target_win.Exists(maxSearchSeconds=1.5):
                root = target_win

        ctrl = root.Control(searchDepth=10, SubName=name)
        if not ctrl.Exists(maxSearchSeconds=1.5):
            return ToolResult(ok=False, error=f"Element '{name}' not found in '{root.Name}'.")
        via = _try_uia_background_invoke(ctrl)
        if via:
            return ToolResult(ok=True, data=f"Activated '{ctrl.Name}' ({ctrl.ControlTypeName}) without moving mouse via {via}.")
        ctrl.Click(simulateMove=False)
        return ToolResult(ok=True, data=f"Clicked '{ctrl.Name}' ({ctrl.ControlTypeName}).")
    except Exception as exc:
        return ToolResult(ok=False, error=f"Failed to click element '{name}': {exc}")


def discord_send_dm(recipient: str, message: str) -> ToolResult:
    """Open a Discord DM via Quick Switcher, verify the target title, and send a message atomically."""
    if sys.platform != "win32":
        return ToolResult(ok=False, error="discord_send_dm is currently Windows-only.")
    user_query = recipient.strip().lstrip("@")
    text = message.strip()
    if not user_query or not text:
        return ToolResult(ok=False, error="Both recipient and message are required.")

    match = _match_window("Discord")
    if not match:
        launch_app("discord")
        deadline = time.time() + 5.0
        while time.time() < deadline:
            time.sleep(0.3)
            match = _match_window("Discord")
            if match:
                break
    if not match:
        return ToolResult(ok=False, error="Could not find an open Discord window.")

    hwnd = match["hwnd"]
    try:
        import pyautogui
        import pyperclip
        import win32gui

        pyautogui.FAILSAFE = True
        _force_foreground(hwnd)
        time.sleep(0.25)

        def _active_title() -> str:
            return (win32gui.GetWindowText(hwnd) or "").strip()

        def _matches_recipient(title: str) -> bool:
            return user_query.lower() in title.lower()

        # Close any leftover modal/Quick Switcher cleanly first.
        pyautogui.press("escape")
        time.sleep(0.15)

        # Only use Quick Switcher if the target DM isn't already active.
        if not _matches_recipient(_active_title()):
            pyautogui.hotkey("ctrl", "k")
            time.sleep(0.4)
            # Clear any leftover text inside Quick Switcher, paste recipient cleanly.
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.05)
            prev_clip = None
            try:
                prev_clip = pyperclip.paste()
            except Exception:
                pass
            pyperclip.copy(user_query)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.75)
            pyautogui.press("enter")
            time.sleep(0.7)
            if prev_clip is not None:
                try:
                    pyperclip.copy(prev_clip)
                except Exception:
                    pass

        title_after = _active_title()
        if not _matches_recipient(title_after):
            return ToolResult(
                ok=False,
                error=(
                    f"Did not switch to '{user_query}' (Discord is still on '{title_after}'). "
                    "Aborted before sending so the message wasn't sent to the wrong person."
                ),
            )

        # Paste and send the message in the verified DM window.
        prev_clip = None
        try:
            prev_clip = pyperclip.paste()
        except Exception:
            pass
        pyperclip.copy(text)
        time.sleep(0.08)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.12)
        pyautogui.press("enter")
        time.sleep(0.15)
        if prev_clip is not None:
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass

        return ToolResult(ok=True, data=f"Sent Discord DM to '{title_after}': {text}")
    except ImportError as exc:
        return ToolResult(ok=False, error=f"Missing dependency for discord_send_dm: {exc}")
    except Exception as exc:
        return ToolResult(ok=False, error=f"discord_send_dm failed: {exc}")


def register_app_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="launch_app",
            description="Launch (or focus if already open) a Windows application or URI (e.g. notepad, chrome, edge, vscode, spotify, discord, settings, calculator, explorer, terminal).",
            parameters={
                "type": "object",
                "properties": {
                    "app_name": {"type": "string", "description": "Application name, alias, executable path, or URI."},
                    "args": {"type": "string", "description": "Optional command-line arguments.", "default": ""},
                },
                "required": ["app_name"],
            },
            handler=launch_app,
            risk=RiskLevel.LOW,
            category="apps",
        )
    )
    registry.register(
        ToolSpec(
            name="list_windows",
            description="List currently open visible desktop windows with titles and screen bounds.",
            parameters={"type": "object", "properties": {}},
            handler=list_windows,
            risk=RiskLevel.LOW,
            category="apps",
        )
    )
    registry.register(
        ToolSpec(
            name="focus_window",
            description="Bring an open window to the foreground by partial or full title.",
            parameters={
                "type": "object",
                "properties": {"title": {"type": "string", "description": "Window title substring."}},
                "required": ["title"],
            },
            handler=focus_window,
            risk=RiskLevel.LOW,
            category="apps",
        )
    )
    registry.register(
        ToolSpec(
            name="window_action",
            description="Minimize, maximize, restore, or close an open window.",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Window title substring."},
                    "action": {
                        "type": "string",
                        "enum": ["minimize", "maximize", "restore", "close"],
                    },
                },
                "required": ["title", "action"],
            },
            handler=window_action,
            risk=RiskLevel.MEDIUM,
            category="apps",
        )
    )
    registry.register(
        ToolSpec(
            name="ui_list_elements",
            description="List accessible UI controls (buttons, inputs, menu items) in the active or named window.",
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {"type": "string", "default": ""},
                    "max_depth": {"type": "integer", "default": 10},
                    "max_items": {"type": "integer", "default": 80},
                },
            },
            handler=ui_list_elements,
            risk=RiskLevel.LOW,
            category="uia",
        )
    )
    registry.register(
        ToolSpec(
            name="ui_invoke_element",
            description=(
                "Invoke a button, menu item, tab, or checkbox in the BACKGROUND using Windows UI Automation "
                "patterns — does NOT move the mouse cursor or steal window focus."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Visible text/name of the control."},
                    "window_title": {"type": "string", "default": ""},
                },
                "required": ["name"],
            },
            handler=ui_invoke_element,
            risk=RiskLevel.LOW,
            category="uia",
        )
    )
    registry.register(
        ToolSpec(
            name="bg_click",
            description=(
                "Send a mouse click in the BACKGROUND via Win32 PostMessage using coordinates relative to the "
                "window's client area — does NOT move the user's real cursor or steal focus."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "window_title": {"type": "string"},
                    "button": {"type": "string", "enum": ["left", "right"], "default": "left"},
                },
                "required": ["x", "y", "window_title"],
            },
            handler=bg_click,
            risk=RiskLevel.MEDIUM,
            category="background",
        )
    )
    registry.register(
        ToolSpec(
            name="bg_send_text",
            description=(
                "Send text to a window in the BACKGROUND via Win32 WM_CHAR (auto-targets child Edit/RichEdit "
                "controls like Notepad) — does NOT move the mouse or steal focus."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "window_title": {"type": "string"},
                    "press_enter": {"type": "boolean", "default": False},
                },
                "required": ["text", "window_title"],
            },
            handler=bg_send_text,
            risk=RiskLevel.MEDIUM,
            category="background",
        )
    )
    registry.register(
        ToolSpec(
            name="ui_click_element",
            description="Click a button, menu item, or control by its accessible name (uses background UIA invoke when supported).",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Visible text/name of the control."},
                    "window_title": {"type": "string", "default": ""},
                },
                "required": ["name"],
            },
            handler=ui_click_element,
            risk=RiskLevel.LOW,
            category="uia",
        )
    )
    registry.register(
        ToolSpec(
            name="discord_send_dm",
            description=(
                "Reliably send a Discord Direct Message in ONE step: focuses Discord, opens Quick Switcher if needed, "
                "selects the recipient, verifies the DM window title matches before sending, and sends the message."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {"type": "string", "description": "Discord username/display name (e.g. 'dadtime')."},
                    "message": {"type": "string", "description": "Exact message text to send."},
                },
                "required": ["recipient", "message"],
            },
            handler=discord_send_dm,
            risk=RiskLevel.MEDIUM,
            category="apps",
        )
    )
