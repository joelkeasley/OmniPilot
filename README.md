# OmniPilot

A Windows-first desktop AI controller that lets your favorite AI (**Ollama**, **LM Studio**, **ChatGPT / OpenAI**, **OpenRouter**, **Anthropic Claude**, or any OpenAI-compatible server) control apps and perform tasks via **global hotkeys**, a **spotlight-style popup chat**, **Screenshot + Ask**, and **local Whisper voice input**.

## Features

- **Bring your own AI**: Built-in presets for Ollama, LM Studio, OpenAI (ChatGPT), OpenRouter, Anthropic (Claude), and Custom OpenAI-compatible endpoints, with live model discovery (`Refresh` in Settings).
- **Global Hotkeys (no admin required)** via Win32 `RegisterHotKey`:
  - `Ctrl+Space` — Toggle quick popup chat (remembers where you drag it, including multi-monitor setups)
  - `Ctrl+Shift+Space` — Start / stop local voice input (offline Whisper STT)
  - `Ctrl+Shift+S` — Instant **Screenshot + Ask** on the monitor under your cursor (hides the popup during capture so nothing is covered)
- **Local Voice STT & optional TTS**: Offline speech-to-text powered by `faster-whisper` + `sounddevice` (with microphone selector, native-rate capture, audio normalization, and automatic CPU fallback), plus optional Windows SAPI voice replies via `pyttsx3`.
- **Hybrid Desktop Control**:
  - **Apps & Windows**: Launch or focus apps by name/alias, Win32 window management, Windows UI Automation inspection/clicking (`uiautomation`), and atomic **`discord_send_dm`** (verifies the target DM window title before sending).
  - **Mouse & Keyboard**: DPI-aware Win32 mouse control (handles negative-X multi-monitor layouts) and clipboard-safe `type_text` for instant multiline typing.
  - **Files, PowerShell & System**: Read/write/list files, run PowerShell, clipboard read/write, media/volume keys, and system stats.
  - **Multi-Monitor Vision**: `list_monitors` and `take_screenshot(window_title=...)` with coordinate grid overlays and automatic `from_screenshot` coordinate mapping.
  - **Browser & MCP Plugins**: Built-in URL open/search/fetch tools plus a live **MCP stdio client** to connect external MCP servers from Settings.
- **Safety & Audit Log**: Configurable confirmation modes (`confirm_risky`, `always_ask`, `auto_low_medium`, `trust_all`), inline **Allow Once / Allow for This Task / Deny** confirmation banner, hard-blocked destructive shell patterns, and JSONL audit logging in `%APPDATA%\OmniPilot\audit.jsonl`.

## Quick Start (From Source)

```powershell
# 1. Create a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install core, voice, and test dependencies
pip install -e ".[voice,dev]"

# 3. Run OmniPilot
python run.py
```

## Building the Windows Installer

Requires **PyInstaller** in `.venv` and **Inno Setup 6**:

```powershell
pip install pyinstaller
.\build_installer.ps1
```

This generates both:
- `dist\OmniPilot\OmniPilot.exe` — standalone app bundle
- `dist\OmniPilot-Setup-0.1.2.exe` — per-user Windows installer with Start Menu/Desktop shortcuts, optional launch-on-startup, and uninstaller

## Local AI Setup

- **Ollama**: Install Ollama, pull a tool-capable model (e.g. `ollama pull llama3.2` or `ollama pull qwen2.5-coder`), and select **Ollama** in OmniPilot.
- **LM Studio**: Start the local server on port `1234`, load a model, select **LM Studio**, and click **Refresh** in Settings.
- **ChatGPT Plus / Pro (no API credits needed)**: Select **ChatGPT (Plus / Pro Sign-In)** in **Settings → AI Providers**, click **Sign in with ChatGPT**, approve **"Use your ChatGPT plan"** in your browser, click **Refresh** to load your plan's models, and click **Save**.
- **ChatGPT / OpenAI (API Key)**: Set `OPENAI_API_KEY` (or enter your key in Settings) and select **OpenAI (ChatGPT)**.

## Connecting MCP Servers

Open **Settings → MCP Plugins** and add a JSON array of stdio servers, for example:

```json
[
  {
    "name": "filesystem",
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\Users\\You\\Documents"],
    "env": {},
    "enabled": true
  }
]
```

## Running Tests

```powershell
pytest
```
