"""Minimal synchronous JSON-RPC 2.0 MCP stdio client for external tool plugins."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from typing import Any

from omnipilot.config import MCPServerConfig
from omnipilot.safety import RiskLevel
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec


class MCPStdioClient:
    """Connects to a local MCP server over stdio and invokes its exposed tools."""

    def __init__(self, config: MCPServerConfig) -> None:
        self.config = config
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._next_id = 1

    def start(self) -> None:
        env = os.environ.copy()
        env.update(self.config.env)
        self._proc = subprocess.Popen(
            [self.config.command, *self.config.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
            bufsize=1,
        )
        self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "omnipilot", "version": "0.1.0"},
            },
        )
        self.notify("notifications/initialized", {})

    def close(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("MCP server is not running.")
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        with self._lock:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise RuntimeError("MCP server is not running.")
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()

            while True:
                line = self._proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"MCP server '{self.config.name}' closed stdout unexpectedly.")
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                if msg.get("id") == req_id:
                    if "error" in msg:
                        raise RuntimeError(f"MCP error: {msg['error']}")
                    return msg.get("result") or {}

    def list_tools(self) -> list[dict[str, Any]]:
        result = self.request("tools/list", {})
        return list(result.get("tools") or [])

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        try:
            result = self.request("tools/call", {"name": tool_name, "arguments": arguments})
            is_error = bool(result.get("isError", False))
            content = result.get("content") or []
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                else:
                    parts.append(json.dumps(item, default=str))
            text = "\n".join(parts).strip() or json.dumps(result, default=str)
            if is_error:
                return ToolResult(ok=False, error=text)
            return ToolResult(ok=True, data=text)
        except Exception as exc:
            return ToolResult(ok=False, error=f"MCP call failed: {exc}")


class MCPManager:
    """Manages lifecycle of multiple MCP stdio servers and registers their tools."""

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry
        self.clients: dict[str, MCPStdioClient] = {}
        self.errors: dict[str, str] = {}

    def sync(self, configs: list[MCPServerConfig]) -> None:
        self.close_all()
        self.errors.clear()
        for cfg in configs:
            if not cfg.enabled:
                continue
            try:
                client = MCPStdioClient(cfg)
                client.start()
                tools = client.list_tools()
                prefix = f"mcp__{_sanitize_name(cfg.name)}__"
                for tool in tools:
                    raw_name = tool.get("name")
                    if not raw_name:
                        continue
                    full_name = f"{prefix}{_sanitize_name(raw_name)}"

                    def _make_handler(c: MCPStdioClient, tname: str):
                        def _handler(**kwargs: Any) -> ToolResult:
                            return c.call_tool(tname, kwargs)
                        return _handler

                    self.registry.register(
                        ToolSpec(
                            name=full_name,
                            description=f"[MCP:{cfg.name}] {tool.get('description', raw_name)}",
                            parameters=tool.get("inputSchema") or {"type": "object", "properties": {}},
                            handler=_make_handler(client, raw_name),
                            risk=RiskLevel.MEDIUM,
                            category=f"mcp:{cfg.name}",
                        )
                    )
                self.clients[cfg.name] = client
            except Exception as exc:
                self.errors[cfg.name] = str(exc)

    def close_all(self) -> None:
        for name, client in list(self.clients.items()):
            self.registry.unregister_prefix(f"mcp__{_sanitize_name(name)}__")
            client.close()
        self.clients.clear()


def _sanitize_name(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in name.strip().lower()).strip("_")
