"""Tests for Win32 hotkey parsing and the MCP stdio JSON-RPC client."""

import sys
from pathlib import Path

import pytest

from omnipilot.config import MCPServerConfig
from omnipilot.hotkeys import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, parse_hotkey
from omnipilot.tools.base import ToolRegistry
from omnipilot.tools.mcp_client import MCPManager


def test_parse_hotkey_variants() -> None:
    mods, vk = parse_hotkey("Ctrl+Shift+Space")
    assert mods == (MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT)
    assert vk == 0x20

    mods2, vk2 = parse_hotkey("Alt+F4")
    assert mods2 == (MOD_NOREPEAT | MOD_ALT)
    assert vk2 == 0x73

    with pytest.raises(ValueError):
        parse_hotkey("Ctrl+Shift")


def test_split_guess_and_help_tab_and_hotkey_pickers(tmp_path: Path, monkeypatch) -> None:
    import os
    from unittest.mock import patch

    from omnipilot.config import AppConfig
    from omnipilot.hotkeys import check_hotkey_availability, guess_hotkey_owner, split_hotkey

    assert split_hotkey("Ctrl+Win+Space") == ("Win+Ctrl", "Space")
    assert "Snipping Tool" in guess_hotkey_owner("Win+Shift+S")
    assert "Task Manager" in guess_hotkey_owner("Ctrl+Shift+Esc")
    ok, msg = check_hotkey_availability("Win+Ctrl+Space", ignore_specs={"Ctrl+Win+Space"})
    assert ok and "OmniPilot" in msg

    monkeypatch.setenv("APPDATA", str(tmp_path))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    _ = app
    with patch("omnipilot.ui.settings_dialog.detect_all_providers", return_value=({}, [])):
        dlg = SettingsDialog(AppConfig())

    assert dlg.hk_popup_mod.currentText() == "Ctrl"
    assert dlg.hk_popup_key.currentText() == "Space"
    tab_titles = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
    assert "Team Roles" in tab_titles
    assert "Help" in tab_titles
    dlg.close()


def test_mcp_stdio_manager_discovers_and_calls_tool(tmp_path: Path) -> None:
    server_script = tmp_path / "mock_mcp.py"
    server_script.write_text(
        '''
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "tools": [
                    {
                        "name": "ping",
                        "description": "Echo text",
                        "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}},
                    }
                ]
            },
        }
    elif method == "tools/call":
        args = msg["params"]["arguments"]
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {"content": [{"type": "text", "text": "pong: " + args.get("msg", "")}]},
        }
    else:
        continue
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
'''.strip(),
        encoding="utf-8",
    )

    registry = ToolRegistry()
    mgr = MCPManager(registry)
    try:
        mgr.sync([MCPServerConfig(name="mock", command=sys.executable, args=[str(server_script)])])
        assert not mgr.errors
        assert "mcp__mock__ping" in registry.names()
        result = registry.execute("mcp__mock__ping", {"msg": "hello"})
        assert result.ok
        assert result.data == "pong: hello"
    finally:
        mgr.close_all()
