"""Safety policy, risk evaluation, confirmation hooks, and audit logging."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from omnipilot.config import SafetyConfig, default_config_dir


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass
class SafetyDecision:
    allowed: bool
    needs_confirmation: bool
    risk: RiskLevel
    reason: str = ""


ConfirmationCallback = Callable[[str, dict[str, Any], RiskLevel, str], bool]


class SafetyGuard:
    """Evaluates tool invocations against user safety settings and logs actions."""

    def __init__(self, config: SafetyConfig, audit_path: Path | None = None) -> None:
        self.config = config
        self.audit_path = audit_path or (default_config_dir() / "audit.jsonl")

    def is_blocked_command(self, command: str) -> str | None:
        lowered = command.lower().strip()
        for pattern in self.config.blocked_commands:
            pat = pattern.lower().strip()
            if not pat:
                continue
            # Avoid false-positives on harmless PowerShell cmdlets like Format-List / Format-Table.
            if pat == "format":
                if re.search(r"(?:^|[;|&(]\s*)format(?:\.com)?\s+[a-z]:", lowered):
                    return "Command attempts to format a disk drive."
                continue
            if pat in lowered:
                return f"Command matches blocked safety pattern: '{pat}'"
        return None

    def evaluate(self, tool_name: str, args: dict[str, Any], base_risk: RiskLevel) -> SafetyDecision:
        # Check hard blocks for shell commands regardless of mode.
        if tool_name == "run_powershell":
            cmd = str(args.get("command", ""))
            blocked_reason = self.is_blocked_command(cmd)
            if blocked_reason:
                return SafetyDecision(
                    allowed=False,
                    needs_confirmation=False,
                    risk=RiskLevel.HIGH,
                    reason=blocked_reason,
                )

        mode = self.config.mode
        if mode == "trust_all":
            return SafetyDecision(allowed=True, needs_confirmation=False, risk=base_risk)
        if mode == "always_ask":
            return SafetyDecision(
                allowed=True,
                needs_confirmation=True,
                risk=base_risk,
                reason=f"Confirmation required (mode: always ask).",
            )
        if mode == "auto_low_medium":
            return SafetyDecision(
                allowed=True,
                needs_confirmation=(base_risk == RiskLevel.HIGH),
                risk=base_risk,
                reason="High-risk action requires approval." if base_risk == RiskLevel.HIGH else "",
            )
        # Default: confirm_risky (confirm medium and high risk actions)
        needs_confirm = base_risk in (RiskLevel.MEDIUM, RiskLevel.HIGH)
        return SafetyDecision(
            allowed=True,
            needs_confirmation=needs_confirm,
            risk=base_risk,
            reason=f"{base_risk.value.title()}-risk action requires your confirmation." if needs_confirm else "",
        )

    def log_action(
        self,
        tool_name: str,
        args: dict[str, Any],
        risk: RiskLevel,
        status: str,
        result_preview: str = "",
    ) -> None:
        if not self.config.audit_log_enabled:
            return
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "tool": tool_name,
                "args": args,
                "risk": risk.value,
                "status": status,
                "result_preview": result_preview[:300],
            }
            with self.audit_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass
