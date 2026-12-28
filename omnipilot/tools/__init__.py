"""Built-in tool registration helper."""

from omnipilot.tools.apps_windows import register_app_tools
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec
from omnipilot.tools.browser import register_browser_tools
from omnipilot.tools.input_control import register_input_tools
from omnipilot.tools.system_files import register_system_tools
from omnipilot.tools.vision import register_vision_tools


def build_default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    register_app_tools(registry)
    register_input_tools(registry)
    register_system_tools(registry)
    register_vision_tools(registry)
    register_browser_tools(registry)
    return registry


__all__ = ["ToolRegistry", "ToolResult", "ToolSpec", "build_default_registry"]
