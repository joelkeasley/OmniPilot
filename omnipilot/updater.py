"""GitHub Releases auto-updater for OmniPilot (pure httpx + stdlib)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from omnipilot import __version__

APP_REPO = "joelkeasley/OmniPilot"
LATEST_RELEASE_API = f"https://api.github.com/repos/{APP_REPO}/releases/latest"


@dataclass
class UpdateInfo:
    tag: str
    version: str
    title: str
    notes: str
    html_url: str
    installer_name: str
    download_url: str
    size_bytes: int = 0


def parse_version(tag: str) -> tuple[int, ...]:
    """Parse version strings like 'v0.2.1' or '0.10.0-beta' into a comparable int tuple."""
    nums = re.findall(r"\d+", tag or "")
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums[:4])


def is_newer_version(latest_tag: str, current_version: str = __version__) -> bool:
    latest = parse_version(latest_tag)
    current = parse_version(current_version)
    length = max(len(latest), len(current))
    latest_padded = latest + (0,) * (length - len(latest))
    current_padded = current + (0,) * (length - len(current))
    return latest_padded > current_padded


def check_for_update(
    current_version: str = __version__,
    repo: str = APP_REPO,
    client: httpx.Client | None = None,
) -> tuple[UpdateInfo | None, str]:
    """Query GitHub Releases for a newer OmniPilot installer.

    Returns (UpdateInfo, status_message) when an update is available, or
    (None, status_message) when up to date or if the check fails.
    """
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"OmniPilot/{current_version}",
    }
    try:
        if client is not None:
            resp = client.get(url, headers=headers)
        else:
            with httpx.Client(timeout=10.0, follow_redirects=True) as c:
                resp = c.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return None, f"Could not check for updates: {exc}"

    if resp.status_code == 404:
        return None, "No published releases found yet."
    if resp.status_code >= 400:
        return None, f"GitHub returned HTTP {resp.status_code} while checking for updates."

    try:
        data = resp.json()
    except ValueError:
        return None, "Unexpected response from GitHub Releases API."

    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None, "Latest release did not specify a version tag."

    if not is_newer_version(tag, current_version):
        return None, f"You're up to date (v{current_version})."

    installer_asset = None
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        if name.lower().endswith(".exe") and "setup" in name.lower():
            installer_asset = asset
            break
    if installer_asset is None:
        return None, f"New release {tag} found, but no Setup .exe asset is attached yet."

    info = UpdateInfo(
        tag=tag,
        version=tag.lstrip("vV"),
        title=str(data.get("name") or f"OmniPilot {tag}"),
        notes=str(data.get("body") or "").strip(),
        html_url=str(data.get("html_url") or f"https://github.com/{repo}/releases/latest"),
        installer_name=str(installer_asset["name"]),
        download_url=str(installer_asset["browser_download_url"]),
        size_bytes=int(installer_asset.get("size") or 0),
    )
    return info, f"Update available: {info.tag} (you have v{current_version})."


def download_update(
    info: UpdateInfo,
    on_progress: Callable[[int, int], None] | None = None,
    dest_dir: Path | None = None,
    client: httpx.Client | None = None,
) -> Path:
    """Download the installer .exe to a temp folder with optional byte-progress callback."""
    target_dir = dest_dir or (Path(tempfile.gettempdir()) / "OmniPilot-Update")
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = os.path.basename(info.installer_name) or f"OmniPilot-Setup-{info.version}.exe"
    target_path = target_dir / safe_name

    headers = {"User-Agent": f"OmniPilot/{__version__}"}

    def _stream_into(c: httpx.Client) -> None:
        with c.stream("GET", info.download_url, headers=headers) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or info.size_bytes or 0)
            downloaded = 0
            with target_path.open("wb") as f:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)

    if client is not None:
        _stream_into(client)
    else:
        with httpx.Client(timeout=300.0, follow_redirects=True) as c:
            _stream_into(c)

    return target_path


def launch_installer(installer_path: Path) -> None:
    """Launch the downloaded Inno Setup installer so it upgrades cleanly after OmniPilot exits."""
    if sys.platform != "win32":
        raise RuntimeError("Installer launch is Windows-only.")
    subprocess.Popen(
        [str(installer_path), "/CLOSEAPPLICATIONS"],
        close_fds=True,
    )
