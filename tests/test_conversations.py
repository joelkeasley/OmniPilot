"""Tests for persistent conversation history and learned per-conversation memory."""

import os
from pathlib import Path

from omnipilot.agent.conversations import ConversationStore, auto_title_from_text
from omnipilot.agent.prompts import build_system_prompt
from omnipilot.config import AppConfig
from omnipilot.providers.base import ChatMessage, ImageAttachment, ToolCall


def test_conversation_store_roundtrip_and_no_raw_images(tmp_path: Path) -> None:
    store = ConversationStore(directory=tmp_path / "conversations")
    conv = store.create()
    assert conv.title == "New Conversation"

    conv.maybe_autotitle("Send a quick test message to dadtime on Discord please")
    assert conv.title.endswith("…")
    assert len(conv.title) <= 40

    assert conv.add_note("User prefers Discord DM name 'dadtime'.")
    assert not conv.add_note("user prefers discord dm name 'dadtime'.")  # deduped case-insensitively

    conv.messages.append(
        ChatMessage(
            role="user",
            content="Check this screen",
            images=[ImageAttachment("image/jpeg", "HUGE_BASE64_DATA")],
        )
    )
    conv.messages.append(
        ChatMessage(
            role="assistant",
            content="Done.",
            tool_calls=[ToolCall(id="c1", name="discord_send_dm", arguments={"recipient": "dadtime", "message": "hi"})],
        )
    )
    store.save(conv)

    # Confirm raw image base64 was NOT written to disk.
    raw_file = next((tmp_path / "conversations").glob("*.json")).read_text(encoding="utf-8")
    assert "HUGE_BASE64_DATA" not in raw_file

    reloaded = store.get_latest_or_create()
    assert reloaded.id == conv.id
    assert reloaded.notes == ["User prefers Discord DM name 'dadtime'."]
    assert len(reloaded.messages) == 2
    assert reloaded.messages[0].images == []
    assert reloaded.messages[1].tool_calls[0].name == "discord_send_dm"

    # Prompt includes learned notes.
    prompt = build_system_prompt(["remember_note"], memory_notes=reloaded.notes)
    assert "Learned memory from earlier in this conversation" in prompt
    assert "dadtime" in prompt

    # Create second conversation and delete first.
    conv2 = store.create("Second chat")
    summaries = store.list_summaries()
    assert len(summaries) == 2
    assert summaries[0].id == conv2.id
    store.delete(conv2.id)
    assert store.get_latest_or_create().id == conv.id


def test_auto_title_and_popup_conversation_bar() -> None:
    assert auto_title_from_text("  open   calculator ") == "open calculator"
    assert auto_title_from_text("") == "New Conversation"

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.popup import PopupWindow

    app = QApplication.instance() or QApplication([])
    _ = app
    cfg = AppConfig()
    popup = PopupWindow(list(cfg.providers), cfg.active_provider)
    assert popup.new_conv_btn.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert popup.del_conv_btn.focusPolicy() == Qt.FocusPolicy.NoFocus

    emitted: list[str] = []
    popup.conversation_selected.connect(emitted.append)
    popup.update_conversations([("c1", "First chat"), ("c2", "Second chat")], active_id="c2")
    assert popup.conv_combo.count() == 2
    assert popup.conv_combo.currentData() == "c2"
    assert emitted == []  # programmatic update must not emit
    popup.close()
