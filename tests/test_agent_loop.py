"""Tests for the multi-step agent loop and confirmation flow."""

from pathlib import Path
from typing import Any

from omnipilot.agent.loop import AgentEvent, AgentLoop
from omnipilot.config import SafetyConfig
from omnipilot.providers.base import ChatMessage, ImageAttachment, LLMProvider, LLMResponse, ToolCall
from omnipilot.safety import RiskLevel, SafetyGuard
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec


class ScriptedProvider(LLMProvider):
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[list[ChatMessage]] = []

    def chat(self, messages: list[ChatMessage], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
        self.calls.append(list(messages))
        return self._responses.pop(0)


def test_agent_executes_tool_and_attaches_screenshot(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="take_screenshot",
            description="snap",
            parameters={"type": "object", "properties": {}},
            handler=lambda: ToolResult(
                ok=True,
                data="100x100 JPEG",
                image=ImageAttachment("image/jpeg", "YWJj"),
            ),
            risk=RiskLevel.LOW,
        )
    )
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="c1", name="take_screenshot", arguments={})],
            ),
            LLMResponse(content="I can see your desktop."),
        ]
    )
    events: list[AgentEvent] = []
    loop = AgentLoop(provider, registry, SafetyGuard(SafetyConfig(), tmp_path / "audit.jsonl"))
    out = loop.run("What is on my screen?", on_event=events.append)

    assert out == "I can see your desktop."
    assert any(e.kind == "tool_result" and e.tool_name == "take_screenshot" for e in events)
    # Second call should include the attached screenshot image.
    assert any(msg.images for msg in provider.calls[1])


def test_agent_respects_user_denial(tmp_path: Path) -> None:
    called = False

    def risky_fn() -> ToolResult:
        nonlocal called
        called = True
        return ToolResult(ok=True, data="ran")

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="dangerous_op",
            description="risky",
            parameters={"type": "object", "properties": {}},
            handler=risky_fn,
            risk=RiskLevel.HIGH,
        )
    )
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="c1", name="dangerous_op", arguments={})],
            ),
            LLMResponse(content="Okay, I skipped it."),
        ]
    )
    loop = AgentLoop(provider, registry, SafetyGuard(SafetyConfig(), tmp_path / "audit.jsonl"))
    out = loop.run("Do risky thing", confirm_fn=lambda *_: False)
    assert out == "Okay, I skipped it."
    assert not called
