"""Multi-step tool-calling agent loop with safety confirmation and streaming events."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from omnipilot.agent.prompts import build_system_prompt
from omnipilot.providers.base import ChatMessage, ImageAttachment, LLMProvider, ProviderError
from omnipilot.safety import ConfirmationCallback, RiskLevel, SafetyGuard
from omnipilot.tools.base import ToolRegistry


@dataclass
class AgentEvent:
    """Progress event emitted during an agent run for UI updates."""

    kind: str  # "thinking" | "tool_call" | "tool_result" | "blocked" | "denied" | "assistant" | "error" | "cancelled"
    text: str = ""
    tool_name: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    risk: str = ""


EventCallback = Callable[[AgentEvent], None]


class AgentLoop:
    """Executes user requests across one or more LLM + tool-call turns."""

    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        safety: SafetyGuard,
        max_steps: int = 12,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.safety = safety
        self.max_steps = max_steps
        self.history: list[ChatMessage] = []
        self._cancel_requested = False

    def reset(self) -> None:
        self.history.clear()

    def cancel(self) -> None:
        self._cancel_requested = True
        try:
            self.provider.cancel()
        except Exception:
            pass

    def run(
        self,
        user_text: str,
        images: list[ImageAttachment] | None = None,
        voice_mode: bool = False,
        background_mode: bool = False,
        on_event: EventCallback | None = None,
        confirm_fn: ConfirmationCallback | None = None,
    ) -> str:
        self._cancel_requested = False
        emit = on_event or (lambda _evt: None)

        system_prompt = build_system_prompt(
            self.registry.names(),
            voice_mode=voice_mode,
            background_mode=background_mode,
        )
        self.history.append(
            ChatMessage(role="user", content=user_text, images=list(images or []))
        )

        # Keep conversation window bounded to stay snappy on local models.
        recent_history = self.history[-24:]
        messages = [ChatMessage(role="system", content=system_prompt), *recent_history]
        tool_schemas = self.registry.to_openai_tools()

        for step in range(self.max_steps):
            if self._cancel_requested:
                emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                return "Cancelled."

            emit(AgentEvent(kind="thinking", text=f"Thinking (step {step + 1})..."))
            try:
                response = self.provider.chat(messages, tools=tool_schemas or None)
            except ProviderError as exc:
                if self._cancel_requested:
                    emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                    return "Cancelled."
                emit(AgentEvent(kind="error", text=str(exc)))
                return f"Error: {exc}"
            except Exception as exc:
                if self._cancel_requested:
                    emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                    return "Cancelled."
                emit(AgentEvent(kind="error", text=f"Unexpected error: {exc}"))
                return f"Error: {exc}"

            if self._cancel_requested:
                emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                return "Cancelled."

            assistant_msg = ChatMessage(
                role="assistant",
                content=response.content,
                tool_calls=response.tool_calls,
            )
            messages.append(assistant_msg)
            self.history.append(assistant_msg)

            if not response.tool_calls:
                final_text = response.content.strip() or "(Done)"
                emit(AgentEvent(kind="assistant", text=final_text))
                return final_text

            for tc in response.tool_calls:
                if self._cancel_requested:
                    emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                    return "Cancelled."

                spec = self.registry.get(tc.name)
                if spec is None:
                    err_text = json.dumps({"ok": False, "error": f"Unknown tool: {tc.name}"})
                    tool_msg = ChatMessage(
                        role="tool", content=err_text, tool_call_id=tc.id, tool_name=tc.name
                    )
                    messages.append(tool_msg)
                    self.history.append(tool_msg)
                    emit(AgentEvent(kind="tool_result", tool_name=tc.name, text=err_text))
                    continue

                decision = self.safety.evaluate(tc.name, tc.arguments, spec.risk)
                emit(
                    AgentEvent(
                        kind="tool_call",
                        tool_name=tc.name,
                        args=tc.arguments,
                        risk=decision.risk.value,
                        text=f"Calling {tc.name}",
                    )
                )

                if not decision.allowed:
                    self.safety.log_action(tc.name, tc.arguments, decision.risk, "blocked", decision.reason)
                    blocked_payload = json.dumps({"ok": False, "error": f"Blocked: {decision.reason}"})
                    emit(AgentEvent(kind="blocked", tool_name=tc.name, text=decision.reason, risk=decision.risk.value))
                    tool_msg = ChatMessage(
                        role="tool", content=blocked_payload, tool_call_id=tc.id, tool_name=tc.name
                    )
                    messages.append(tool_msg)
                    self.history.append(tool_msg)
                    continue

                if decision.needs_confirmation:
                    approved = False
                    if confirm_fn is not None:
                        approved = bool(confirm_fn(tc.name, tc.arguments, decision.risk, decision.reason))
                    if not approved:
                        self.safety.log_action(tc.name, tc.arguments, decision.risk, "denied", "User denied action.")
                        denied_payload = json.dumps({"ok": False, "error": "User denied this action."})
                        emit(AgentEvent(kind="denied", tool_name=tc.name, text="Action denied by user."))
                        tool_msg = ChatMessage(
                            role="tool", content=denied_payload, tool_call_id=tc.id, tool_name=tc.name
                        )
                        messages.append(tool_msg)
                        self.history.append(tool_msg)
                        continue

                result = self.registry.execute(tc.name, tc.arguments)
                if self._cancel_requested:
                    emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                    return "Cancelled."
                result_str = result.to_json()
                self.safety.log_action(
                    tc.name,
                    tc.arguments,
                    spec.risk if isinstance(spec.risk, RiskLevel) else RiskLevel.LOW,
                    "ok" if result.ok else "error",
                    result_str,
                )
                emit(
                    AgentEvent(
                        kind="tool_result",
                        tool_name=tc.name,
                        text=result.summary(),
                    )
                )
                tool_msg = ChatMessage(
                    role="tool",
                    content=result_str,
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                )
                messages.append(tool_msg)
                self.history.append(tool_msg)

                # If a tool returned a screenshot attachment, append it as a user vision message
                # so the model can inspect the image on the next step.
                if result.image is not None:
                    img_msg = ChatMessage(
                        role="user",
                        content=f"Here is the screenshot captured by {tc.name}.",
                        images=[result.image],
                    )
                    messages.append(img_msg)

        msg = f"Stopped after reaching maximum steps ({self.max_steps})."
        emit(AgentEvent(kind="assistant", text=msg))
        return msg
