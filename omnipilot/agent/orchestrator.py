"""Multi-model Team Orchestrator: splits complex tasks across Planner, Executor, and Vision models."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from omnipilot.agent.loop import AgentEvent, AgentLoop, EventCallback
from omnipilot.providers.base import ChatMessage, ImageAttachment, LLMProvider, ProviderError
from omnipilot.safety import ConfirmationCallback, SafetyGuard
from omnipilot.tools.base import ToolRegistry


@dataclass
class Subtask:
    role: str  # "planner" | "executor" | "vision"
    goal: str


def parse_plan_json(raw_text: str, max_subtasks: int = 6) -> list[Subtask]:
    """Extract a clean list of Subtask items from a Planner response (handles code fences)."""
    text = (raw_text or "").strip()
    if not text:
        return []
    # Strip ```json ... ``` fences if present.
    fenced = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()

    # Locate the JSON array span even if the model added brief prose around it.
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []

    tasks: list[Subtask] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        goal = str(item.get("goal") or item.get("task") or "").strip()
        if not goal:
            continue
        role = str(item.get("role") or "executor").strip().lower()
        if role not in ("planner", "executor", "vision"):
            role = "executor"
        tasks.append(Subtask(role=role, goal=goal))
        if len(tasks) >= max(1, max_subtasks):
            break
    return tasks


class TeamOrchestrator:
    """Coordinates a Planner, Executor, and optional Vision model to complete complex desktop tasks."""

    def __init__(
        self,
        planner_provider: LLMProvider,
        planner_label: str,
        executor_provider: LLMProvider,
        executor_label: str,
        vision_provider: LLMProvider,
        vision_label: str,
        registry: ToolRegistry,
        safety: SafetyGuard,
        max_subtasks: int = 6,
        max_subtask_steps: int = 10,
        verify_result: bool = True,
    ) -> None:
        self.roles: dict[str, tuple[LLMProvider, str]] = {
            "planner": (planner_provider, planner_label),
            "executor": (executor_provider, executor_label),
            "vision": (vision_provider, vision_label),
        }
        self.registry = registry
        self.safety = safety
        self.max_subtasks = max(1, max_subtasks)
        self.max_subtask_steps = max(2, max_subtask_steps)
        self.verify_result = verify_result
        self._cancel_requested = False
        self._active_loop: AgentLoop | None = None

    def cancel(self) -> None:
        self._cancel_requested = True
        if self._active_loop is not None:
            self._active_loop.cancel()
        for prov, _label in self.roles.values():
            try:
                prov.cancel()
            except Exception:
                pass

    def _plan(
        self,
        user_text: str,
        images: list[ImageAttachment] | None,
        memory_notes: list[str] | None,
    ) -> list[Subtask]:
        planner, _label = self.roles["planner"]
        tool_list = ", ".join(self.registry.names())
        notes_block = ""
        if memory_notes:
            notes_block = "Remembered notes:\n" + "\n".join(f"- {n}" for n in memory_notes) + "\n\n"
        img_hint = "Note: A screenshot is attached — include a 'vision' step first if inspecting it helps.\n" if images else ""
        prompt = (
            "You are the Planner for OmniPilot, a multi-model Windows desktop assistant.\n"
            f"Available tools: {tool_list}.\n"
            "Roles:\n"
            "- executor: fast worker for PowerShell, file ops, launching apps, typing, window control\n"
            "- vision: inspects screenshots and finds visual UI elements\n"
            "- planner: reasoning, synthesis, writing long content, or final verification\n\n"
            f"{notes_block}{img_hint}"
            f"Break the user's request into 1 to {self.max_subtasks} concise sequential subtasks.\n"
            "If the request is simple (one step), return a 1-item array.\n"
            'Respond ONLY with a valid JSON array like: [{"role": "executor", "goal": "..."}]\n\n'
            f"User request: {user_text}"
        )
        msg = ChatMessage(role="user", content=prompt, images=list(images or []))
        try:
            resp = planner.chat([msg], tools=None)
            tasks = parse_plan_json(resp.content, max_subtasks=self.max_subtasks)
            if tasks:
                return tasks
        except ProviderError:
            if self._cancel_requested:
                return []
        except Exception:
            if self._cancel_requested:
                return []
        # Safe fallback: run as a single direct task.
        return [Subtask(role="vision" if images else "executor", goal=user_text)]

    def run(
        self,
        user_text: str,
        images: list[ImageAttachment] | None = None,
        voice_mode: bool = False,
        background_mode: bool = False,
        memory_notes: list[str] | None = None,
        on_event: EventCallback | None = None,
        confirm_fn: ConfirmationCallback | None = None,
    ) -> str:
        self._cancel_requested = False
        emit = on_event or (lambda _evt: None)
        planner_prov, planner_label = self.roles["planner"]

        emit(AgentEvent(kind="thinking", text=f"Planner ({planner_label}) planning subtasks..."))
        subtasks = self._plan(user_text, images=images, memory_notes=memory_notes)
        if self._cancel_requested:
            emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
            return "Cancelled."

        plan_lines = "\n".join(
            f"  {i + 1}. [{t.role.title()} · {self.roles[t.role][1]}] {t.goal}"
            for i, t in enumerate(subtasks)
        )
        emit(
            AgentEvent(
                kind="tool_result",
                tool_name=f"team plan ({planner_label})",
                text=f"{len(subtasks)} subtask(s):\n{plan_lines}",
            )
        )

        step_summaries: list[str] = []
        last_output = ""
        for idx, task in enumerate(subtasks, start=1):
            if self._cancel_requested:
                emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                return "Cancelled."

            role = task.role
            if idx == 1 and images and role == "executor":
                role = "vision"
            provider, label = self.roles.get(role, self.roles["executor"])
            tag = f"{idx}/{len(subtasks)} · {role.title()} ({label})"

            emit(AgentEvent(kind="tool_call", tool_name=tag, text=task.goal))
            loop = AgentLoop(
                provider=provider,
                registry=self.registry,
                safety=self.safety,
                max_steps=self.max_subtask_steps,
            )
            self._active_loop = loop

            handoff = ""
            if step_summaries:
                trimmed = "\n".join(s[:700] for s in step_summaries[-4:])
                handoff = f"\n\nCompleted prior steps:\n{trimmed}\n"

            sub_prompt = (
                f"Overall user goal: {user_text}\n"
                f"Your assigned subtask ({idx}/{len(subtasks)}): {task.goal}"
                f"{handoff}\n"
                "Complete this subtask concisely using tools if needed, and report the key result or file paths."
            )

            def _wrapped_emit(evt: AgentEvent, _tag: str = tag) -> None:
                if evt.kind == "assistant":
                    emit(AgentEvent(kind="tool_result", tool_name=_tag, text=evt.text))
                elif evt.kind == "thinking":
                    emit(AgentEvent(kind="thinking", text=f"[{_tag}] {evt.text}"))
                else:
                    emit(evt)

            sub_images = images if idx == 1 and images else None
            out = loop.run(
                sub_prompt,
                images=sub_images,
                voice_mode=False,
                background_mode=background_mode,
                memory_notes=memory_notes,
                on_event=_wrapped_emit,
                confirm_fn=confirm_fn,
            )
            self._active_loop = None
            last_output = out
            step_summaries.append(f"Step {idx} ({role}): {out}")

        if self._cancel_requested:
            emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
            return "Cancelled."

        if len(subtasks) == 1 or not self.verify_result:
            emit(AgentEvent(kind="assistant", text=last_output))
            return last_output

        emit(AgentEvent(kind="thinking", text=f"Planner ({planner_label}) verifying result..."))
        style = (
            "Reply in 1-2 short natural spoken sentences."
            if voice_mode
            else "Give a concise final summary of what was completed (and clearly call out anything incomplete)."
        )
        verify_prompt = (
            f"Original user request: {user_text}\n\n"
            "Subtask results:\n" + "\n".join(step_summaries) + "\n\n"
            f"{style}"
        )
        try:
            resp = planner_prov.chat([ChatMessage(role="user", content=verify_prompt)], tools=None)
            final = resp.content.strip() or last_output
        except Exception:
            if self._cancel_requested:
                emit(AgentEvent(kind="cancelled", text="Cancelled by user."))
                return "Cancelled."
            final = last_output

        emit(AgentEvent(kind="assistant", text=final))
        return final
