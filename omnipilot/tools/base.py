"""Tool registry and result types for OmniPilot."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from omnipilot.providers.base import ImageAttachment
from omnipilot.safety import RiskLevel


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    error: str = ""
    image: ImageAttachment | None = None

    def to_json(self) -> str:
        payload: dict[str, Any] = {"ok": self.ok}
        if self.ok:
            payload["data"] = self.data
        else:
            payload["error"] = self.error
        return json.dumps(payload, default=str)

    def summary(self) -> str:
        if not self.ok:
            return f"Error: {self.error}"
        if self.image is not None:
            return f"Captured image ({self.data})"
        text = self.data if isinstance(self.data, str) else json.dumps(self.data, default=str)
        return text[:180] + ("..." if len(text) > 180 else "")


ToolHandler = Callable[..., ToolResult]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    risk: RiskLevel = RiskLevel.LOW
    category: str = "general"

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """Stores built-in and MCP-discovered tools and dispatches execution safely."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def unregister_prefix(self, prefix: str) -> None:
        for name in [k for k in self._tools if k.startswith(prefix)]:
            del self._tools[name]

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools.keys())

    def all_specs(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def to_openai_tools(self) -> list[dict[str, Any]]:
        return [spec.to_openai_schema() for spec in self._tools.values()]

    def execute(self, name: str, args: dict[str, Any] | None = None) -> ToolResult:
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(ok=False, error=f"Unknown tool: {name}")
        try:
            return spec.handler(**(args or {}))
        except TypeError as exc:
            return ToolResult(ok=False, error=f"Invalid arguments for {name}: {exc}")
        except Exception as exc:
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
