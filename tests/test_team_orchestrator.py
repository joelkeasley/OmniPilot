"""Tests for Multi-Model Team Orchestrator, TeamConfig persistence, and Team UI controls."""

import os
from pathlib import Path
from unittest.mock import patch

from omnipilot.agent.loop import AgentEvent
from omnipilot.agent.orchestrator import TeamOrchestrator, parse_plan_json
from omnipilot.config import AppConfig, SafetyConfig, TeamConfig
from omnipilot.providers.base import ImageAttachment, LLMProvider, LLMResponse, ToolCall
from omnipilot.safety import RiskLevel, SafetyGuard
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec


def test_parse_plan_json_variants() -> None:
    fenced = 'Sure! Here is the plan:\n```json\n[{"role": "executor", "goal": "Gather specs"}, {"role": "unknown", "goal": "Save file"}]\n```'
    tasks = parse_plan_json(fenced, max_subtasks=6)
    assert len(tasks) == 2
    assert tasks[0].role == "executor"
    assert tasks[0].goal == "Gather specs"
    assert tasks[1].role == "executor"  # unknown role safely normalizes

    assert parse_plan_json("not json at all") == []
    many = parse_plan_json('[{"role":"executor","goal":"a"},{"role":"executor","goal":"b"},{"role":"executor","goal":"c"}]', max_subtasks=2)
    assert len(many) == 2


def test_team_orchestrator_splits_executes_and_verifies(tmp_path: Path) -> None:
    class FakePlanner(LLMProvider):
        def __init__(self) -> None:
            self.calls = 0

        def chat(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content='[{"role":"vision","goal":"Inspect screenshot"},{"role":"executor","goal":"Create report"}]'
                )
            return LLMResponse(content="Verified: screenshot inspected and report created.")

    class FakeVision(LLMProvider):
        def __init__(self) -> None:
            self.saw_image = False

        def chat(self, messages, tools=None):
            if any(m.images for m in messages):
                self.saw_image = True
            return LLMResponse(content="Detected Excel icon on screen.")

    class FakeExecutor(LLMProvider):
        def __init__(self) -> None:
            self.step = 0

        def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return LLMResponse(content="", tool_calls=[ToolCall(id="t1", name="make_report", arguments={})])
            return LLMResponse(content="Saved report.xlsx to Desktop.")

    ran_tool = False

    def make_report() -> ToolResult:
        nonlocal ran_tool
        ran_tool = True
        return ToolResult(ok=True, data="report.xlsx created")

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="make_report",
            description="create report",
            parameters={"type": "object", "properties": {}},
            handler=make_report,
            risk=RiskLevel.LOW,
        )
    )

    planner = FakePlanner()
    vision = FakeVision()
    executor = FakeExecutor()
    orch = TeamOrchestrator(
        planner_provider=planner,
        planner_label="Gemini",
        executor_provider=executor,
        executor_label="LM Studio",
        vision_provider=vision,
        vision_label="GPT-4o",
        registry=registry,
        safety=SafetyGuard(SafetyConfig(), tmp_path / "audit.jsonl"),
    )
    events: list[AgentEvent] = []
    final = orch.run(
        "Look at screen and create report",
        images=[ImageAttachment("image/jpeg", "YWJj")],
        on_event=events.append,
    )
    assert ran_tool
    assert vision.saw_image
    assert final == "Verified: screenshot inspected and report created."
    assert any("team plan" in e.tool_name for e in events)
    assert planner.calls == 2


def test_team_config_and_ui_controls(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfg = AppConfig(
        team=TeamConfig(
            enabled=True,
            planner_provider="Google Gemini (AI Studio)",
            executor_provider="LM Studio",
            vision_provider="ChatGPT (Plus / Pro Sign-In)",
            max_subtasks=8,
            verify_result=True,
        )
    )
    reloaded = AppConfig.from_dict(cfg.to_dict())
    assert reloaded.team.enabled is True
    assert reloaded.team.planner_provider == "Google Gemini (AI Studio)"
    assert reloaded.team.executor_provider == "LM Studio"
    assert reloaded.team.max_subtasks == 8

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow
    from omnipilot.ui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    _ = app
    popup = PopupWindow(list(cfg.providers), cfg.active_provider)
    assert popup.team_btn.focusPolicy() == Qt.FocusPolicy.NoFocus
    emitted: list[bool] = []
    popup.team_toggled.connect(emitted.append)
    popup.set_team_mode(True)
    assert popup.team_btn.isChecked()
    assert popup.team_btn.text() == "Team ✓"
    assert emitted == []
    popup.close()

    with patch("omnipilot.ui.settings_dialog.detect_all_providers", return_value=({}, [])):
        dlg = SettingsDialog(cfg)
    assert dlg.t_enabled.isChecked()
    assert dlg.t_executor.currentData() == "LM Studio"
    assert dlg.t_planner.currentData() == "Google Gemini (AI Studio)"
    dlg.close()
