"""File system, PowerShell, clipboard, media keys, and system info tools."""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from pathlib import Path

from omnipilot.safety import RiskLevel
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec


def run_powershell(command: str, timeout: int = 30) -> ToolResult:
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=max(5, min(timeout, 120)),
        )
        stdout = (completed.stdout or "").strip()
        stderr = (completed.stderr or "").strip()
        combined = stdout
        if stderr:
            combined = f"{stdout}\n[stderr]\n{stderr}".strip()
        if len(combined) > 6000:
            combined = combined[:6000] + "\n... (truncated)"
        return ToolResult(
            ok=completed.returncode == 0,
            data={"exit_code": completed.returncode, "output": combined},
            error=stderr[:500] if completed.returncode != 0 else "",
        )
    except subprocess.TimeoutExpired:
        return ToolResult(ok=False, error=f"PowerShell command timed out after {timeout}s.")


def list_directory(path: str = ".") -> ToolResult:
    target = Path(os.path.expandvars(path)).expanduser()
    if not target.exists():
        return ToolResult(ok=False, error=f"Path does not exist: {target}")
    if not target.is_dir():
        return ToolResult(ok=False, error=f"Path is not a directory: {target}")
    entries = []
    for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:100]:
        entries.append(
            {
                "name": item.name,
                "type": "dir" if item.is_dir() else "file",
                "size": item.stat().st_size if item.is_file() else None,
            }
        )
    return ToolResult(ok=True, data={"path": str(target), "entries": entries})


def read_text_file(path: str, max_chars: int = 8000) -> ToolResult:
    target = Path(os.path.expandvars(path)).expanduser()
    if not target.is_file():
        return ToolResult(ok=False, error=f"File not found: {target}")
    content = target.read_text(encoding="utf-8", errors="replace")
    truncated = len(content) > max_chars
    return ToolResult(
        ok=True,
        data={"path": str(target), "content": content[:max_chars], "truncated": truncated},
    )


def write_text_file(path: str, content: str, append: bool = False) -> ToolResult:
    target = Path(os.path.expandvars(path)).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with target.open(mode, encoding="utf-8") as f:
        f.write(content)
    return ToolResult(ok=True, data=f"{'Appended to' if append else 'Wrote'} {target} ({len(content)} chars).")


def open_path(path: str) -> ToolResult:
    target = os.path.expandvars(os.path.expanduser(path))
    if sys.platform == "win32":
        os.startfile(target)  # type: ignore[attr-defined]
        return ToolResult(ok=True, data=f"Opened '{target}'.")
    return ToolResult(ok=False, error="open_path is currently Windows-only.")


def clipboard_get() -> ToolResult:
    try:
        import pyperclip

        return ToolResult(ok=True, data=pyperclip.paste()[:4000])
    except ImportError:
        return ToolResult(ok=False, error="pyperclip is not installed.")


def clipboard_set(text: str) -> ToolResult:
    try:
        import pyperclip

        pyperclip.copy(text)
        return ToolResult(ok=True, data=f"Copied {len(text)} characters to clipboard.")
    except ImportError:
        return ToolResult(ok=False, error="pyperclip is not installed.")


def media_key(action: str) -> ToolResult:
    """Trigger Windows media or volume hardware keys."""
    mapping = {
        "volume_up": "volumeup",
        "volume_down": "volumedown",
        "mute": "volumemute",
        "play_pause": "playpause",
        "next": "nexttrack",
        "prev": "prevtrack",
    }
    key = mapping.get(action.lower().strip())
    if not key:
        return ToolResult(ok=False, error=f"Unknown media action '{action}'.")
    try:
        import pyautogui

        pyautogui.press(key)
        return ToolResult(ok=True, data=f"Sent media key: {action}.")
    except ImportError:
        return ToolResult(ok=False, error="pyautogui is not installed.")


def system_info() -> ToolResult:
    info: dict[str, object] = {
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "machine": platform.machine(),
        "user": os.environ.get("USERNAME", ""),
    }
    try:
        import psutil

        vm = psutil.virtual_memory()
        info["cpu_percent"] = psutil.cpu_percent(interval=0.1)
        info["memory_percent"] = vm.percent
        battery = psutil.sensors_battery()
        if battery is not None:
            info["battery_percent"] = round(battery.percent, 1)
            info["power_plugged"] = battery.power_plugged
    except ImportError:
        pass
    return ToolResult(ok=True, data=info)


def register_system_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="run_powershell",
            description="Execute a PowerShell command on Windows and return stdout/stderr.",
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command to execute."},
                    "timeout": {"type": "integer", "default": 30},
                },
                "required": ["command"],
            },
            handler=run_powershell,
            risk=RiskLevel.HIGH,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="list_directory",
            description="List files and folders inside a directory path.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "default": "."}},
            },
            handler=list_directory,
            risk=RiskLevel.LOW,
            category="files",
        )
    )
    registry.register(
        ToolSpec(
            name="read_text_file",
            description="Read contents of a local text file.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "max_chars": {"type": "integer", "default": 8000},
                },
                "required": ["path"],
            },
            handler=read_text_file,
            risk=RiskLevel.LOW,
            category="files",
        )
    )
    registry.register(
        ToolSpec(
            name="write_text_file",
            description="Write or append text to a local file.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "append": {"type": "boolean", "default": False},
                },
                "required": ["path", "content"],
            },
            handler=write_text_file,
            risk=RiskLevel.MEDIUM,
            category="files",
        )
    )
    registry.register(
        ToolSpec(
            name="open_path",
            description="Open a file or folder with the default Windows application.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            handler=open_path,
            risk=RiskLevel.LOW,
            category="files",
        )
    )
    registry.register(
        ToolSpec(
            name="clipboard_get",
            description="Read current text from the Windows clipboard.",
            parameters={"type": "object", "properties": {}},
            handler=clipboard_get,
            risk=RiskLevel.LOW,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="clipboard_set",
            description="Copy text to the Windows clipboard.",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            handler=clipboard_set,
            risk=RiskLevel.LOW,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="media_key",
            description="Control system volume or media playback.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["volume_up", "volume_down", "mute", "play_pause", "next", "prev"],
                    }
                },
                "required": ["action"],
            },
            handler=media_key,
            risk=RiskLevel.LOW,
            category="system",
        )
    )
    registry.register(
        ToolSpec(
            name="system_info",
            description="Get OS version, CPU, RAM, and battery status.",
            parameters={"type": "object", "properties": {}},
            handler=system_info,
            risk=RiskLevel.LOW,
            category="system",
        )
    )
