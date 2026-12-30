"""Tests for GitHub Releases auto-updater version parsing, checking, downloading, and config."""

import os
from pathlib import Path
from unittest.mock import patch

import httpx

from omnipilot.config import AppConfig
from omnipilot.updater import UpdateInfo, check_for_update, download_update, is_newer_version, parse_version


def test_version_parsing_and_comparison() -> None:
    assert parse_version("v0.2.1") == (0, 2, 1)
    assert parse_version("1.0.0-beta.2") == (1, 0, 0, 2)
    assert is_newer_version("v0.2.1", "0.2.0") is True
    assert is_newer_version("v0.10.0", "0.2.0") is True
    assert is_newer_version("v0.2.0", "0.2.0") is False
    assert is_newer_version("v0.1.9", "0.2.0") is False


def test_check_for_update_newer_uptodate_and_error() -> None:
    def newer_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "tag_name": "v0.3.0",
                "name": "OmniPilot v0.3.0",
                "body": "Bug fixes and speed improvements.",
                "html_url": "https://github.com/joelkeasley/OmniPilot/releases/tag/v0.3.0",
                "assets": [
                    {
                        "name": "OmniPilot-Setup-0.3.0.exe",
                        "browser_download_url": "https://example.com/OmniPilot-Setup-0.3.0.exe",
                        "size": 123456,
                    }
                ],
            },
        )

    info, msg = check_for_update(
        current_version="0.2.0",
        client=httpx.Client(transport=httpx.MockTransport(newer_handler)),
    )
    assert info is not None
    assert info.tag == "v0.3.0"
    assert info.installer_name == "OmniPilot-Setup-0.3.0.exe"
    assert "v0.3.0" in msg

    same_info, same_msg = check_for_update(
        current_version="0.3.0",
        client=httpx.Client(transport=httpx.MockTransport(newer_handler)),
    )
    assert same_info is None
    assert "up to date" in same_msg.lower()

    def err_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    err_info, err_msg = check_for_update(
        current_version="0.2.0",
        client=httpx.Client(transport=httpx.MockTransport(err_handler)),
    )
    assert err_info is None
    assert "could not check" in err_msg.lower()


def test_download_update_streams_and_reports_progress(tmp_path: Path) -> None:
    payload = b"MZ" + b"0" * 1024

    def dl_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload, headers={"Content-Length": str(len(payload))})

    info = UpdateInfo(
        tag="v0.3.0",
        version="0.3.0",
        title="OmniPilot v0.3.0",
        notes="",
        html_url="",
        installer_name="OmniPilot-Setup-0.3.0.exe",
        download_url="https://example.com/OmniPilot-Setup-0.3.0.exe",
        size_bytes=len(payload),
    )
    progress: list[tuple[int, int]] = []
    out = download_update(
        info,
        on_progress=lambda got, total: progress.append((got, total)),
        dest_dir=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(dl_handler)),
    )
    assert out.exists()
    assert out.read_bytes() == payload
    assert progress[-1] == (len(payload), len(payload))


def test_auto_check_updates_config_and_settings_ui(tmp_path: Path, monkeypatch) -> None:
    cfg = AppConfig(auto_check_updates=False)
    assert AppConfig.from_dict(cfg.to_dict()).auto_check_updates is False

    monkeypatch.setenv("APPDATA", str(tmp_path))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    from omnipilot.ui.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    _ = app
    with patch("omnipilot.ui.settings_dialog.detect_all_providers", return_value=({}, [])):
        dlg = SettingsDialog(cfg)
    assert not dlg.auto_update_cb.isChecked()
    assert dlg.check_update_btn is not None
    dlg.close()
