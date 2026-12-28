"""Tests for tool registry, built-in tools, and browser helpers."""

from pathlib import Path

from omnipilot.tools import build_default_registry
from omnipilot.tools.browser import _strip_html


def test_default_registry_contains_core_tools() -> None:
    registry = build_default_registry()
    names = set(registry.names())
    for expected in (
        "launch_app",
        "list_windows",
        "focus_window",
        "ui_list_elements",
        "ui_click_element",
        "mouse_click",
        "type_text",
        "press_hotkey",
        "run_powershell",
        "list_directory",
        "read_text_file",
        "write_text_file",
        "take_screenshot",
        "open_url",
        "web_search",
        "fetch_webpage_text",
    ):
        assert expected in names

    schemas = registry.to_openai_tools()
    assert len(schemas) == len(names)


def test_file_tools_roundtrip(tmp_path: Path) -> None:
    registry = build_default_registry()
    target = tmp_path / "hello.txt"

    w = registry.execute("write_text_file", {"path": str(target), "content": "Hello OmniPilot"})
    assert w.ok

    r = registry.execute("read_text_file", {"path": str(target)})
    assert r.ok
    assert r.data["content"] == "Hello OmniPilot"

    ls = registry.execute("list_directory", {"path": str(tmp_path)})
    assert ls.ok
    assert ls.data["entries"][0]["name"] == "hello.txt"


def test_strip_html() -> None:
    raw = "<html><head><style>body{color:red}</style></head><body><h1>Hi</h1><script>x=1</script><p>World &amp; AI</p></body></html>"
    assert _strip_html(raw) == "Hi World & AI"
