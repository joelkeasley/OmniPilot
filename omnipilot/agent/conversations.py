"""Persistent conversations and per-conversation learned memory stored as JSON in %APPDATA%."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omnipilot.config import default_config_dir
from omnipilot.providers.base import ChatMessage, ToolCall


def default_conversations_dir() -> Path:
    return default_config_dir() / "conversations"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_message(msg: ChatMessage) -> dict[str, Any]:
    # Never persist raw base64 screenshots so conversation files stay small and clean.
    data: dict[str, Any] = {"role": msg.role, "content": msg.content}
    if msg.tool_calls:
        data["tool_calls"] = [
            {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
            for tc in msg.tool_calls
        ]
    if msg.tool_call_id:
        data["tool_call_id"] = msg.tool_call_id
    if msg.tool_name:
        data["tool_name"] = msg.tool_name
    return data


def _deserialize_message(raw: dict[str, Any]) -> ChatMessage:
    calls = [
        ToolCall(
            id=str(tc.get("id", "")),
            name=str(tc.get("name", "")),
            arguments=dict(tc.get("arguments") or {}),
        )
        for tc in (raw.get("tool_calls") or [])
        if isinstance(tc, dict)
    ]
    return ChatMessage(
        role=str(raw.get("role", "user")),
        content=str(raw.get("content", "")),
        tool_calls=calls,
        tool_call_id=raw.get("tool_call_id"),
        tool_name=raw.get("tool_name"),
    )


def auto_title_from_text(text: str, max_len: int = 40) -> str:
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return "New Conversation"
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


@dataclass
class Conversation:
    id: str
    title: str = "New Conversation"
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    messages: list[ChatMessage] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add_note(self, note: str, max_notes: int = 40) -> bool:
        cleaned = " ".join((note or "").strip().split())
        if not cleaned:
            return False
        if any(existing.lower() == cleaned.lower() for existing in self.notes):
            return False
        self.notes.append(cleaned)
        if len(self.notes) > max_notes:
            self.notes = self.notes[-max_notes:]
        self.updated_at = _now_iso()
        return True

    def maybe_autotitle(self, first_user_text: str) -> None:
        if self.title == "New Conversation" and first_user_text.strip():
            self.title = auto_title_from_text(first_user_text)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "notes": list(self.notes),
            "messages": [_serialize_message(m) for m in self.messages],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Conversation":
        messages = [
            _deserialize_message(m)
            for m in (data.get("messages") or [])
            if isinstance(m, dict)
        ]
        notes = [str(n).strip() for n in (data.get("notes") or []) if str(n).strip()]
        return cls(
            id=str(data.get("id") or f"conv_{uuid.uuid4().hex[:10]}"),
            title=str(data.get("title") or "New Conversation"),
            created_at=str(data.get("created_at") or _now_iso()),
            updated_at=str(data.get("updated_at") or _now_iso()),
            messages=messages,
            notes=notes,
        )


@dataclass
class ConversationSummary:
    id: str
    title: str
    updated_at: str
    message_count: int


class ConversationStore:
    """File-backed store of OmniPilot conversations."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or default_conversations_dir()

    def _path_for(self, conv_id: str) -> Path:
        safe = "".join(ch for ch in conv_id if ch.isalnum() or ch in ("_", "-"))
        return self.directory / f"{safe}.json"

    def create(self, title: str = "New Conversation") -> Conversation:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        conv = Conversation(id=f"conv_{stamp}_{uuid.uuid4().hex[:6]}", title=title)
        self.save(conv)
        return conv

    def save(self, conv: Conversation) -> None:
        conv.updated_at = _now_iso()
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self._path_for(conv.id)
            target.write_text(json.dumps(conv.to_dict(), indent=2), encoding="utf-8")
        except Exception:
            pass

    def load(self, conv_id: str) -> Conversation | None:
        try:
            target = self._path_for(conv_id)
            if not target.exists():
                return None
            raw = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return None
            return Conversation.from_dict(raw)
        except Exception:
            return None

    def delete(self, conv_id: str) -> None:
        try:
            target = self._path_for(conv_id)
            if target.exists():
                target.unlink()
        except Exception:
            pass

    def list_summaries(self) -> list[ConversationSummary]:
        items: list[ConversationSummary] = []
        try:
            if not self.directory.exists():
                return items
            for path in self.directory.glob("*.json"):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    items.append(
                        ConversationSummary(
                            id=str(raw.get("id") or path.stem),
                            title=str(raw.get("title") or "New Conversation"),
                            updated_at=str(raw.get("updated_at") or ""),
                            message_count=len(raw.get("messages") or []),
                        )
                    )
                except Exception:
                    continue
        except Exception:
            return items
        items.sort(key=lambda s: s.updated_at, reverse=True)
        return items

    def get_latest_or_create(self) -> Conversation:
        summaries = self.list_summaries()
        for summary in summaries:
            conv = self.load(summary.id)
            if conv is not None:
                return conv
        return self.create()
