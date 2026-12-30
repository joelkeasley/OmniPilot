# OmniPilot

A Windows-first desktop AI controller that lets your favorite AI (**Ollama**, **LM Studio**, **ChatGPT / OpenAI**, **OpenRouter**, **Anthropic Claude**, or any OpenAI-compatible server) control apps and perform tasks via **global hotkeys**, a **spotlight-style popup chat**, **Screenshot + Ask**, and **local Whisper voice input**.

## Features

- **Bring your own AI**: Built-in presets for Ollama, LM Studio, OpenAI (ChatGPT), OpenRouter, Anthropic (Claude), and Custom OpenAI-compatible endpoints, with live model discovery (`Refresh` in Settings).
- **Global Hotkeys (no admin required)** via Win32 `RegisterHotKey`:
  - `Ctrl+Space` — Toggle quick popup chat (remembers where you drag it, including multi-monitor setups)
  - `Ctrl+Shift+Space` — Start / stop local voice input (offline Whisper STT)
  - `Ctrl+Shift+S` — Instant **Screenshot + Ask** on the monitor under your cursor (hides the popup during capture so nothing is covered)
- **Local Voice STT & Neural TTS**: Offline speech-to-text powered by `faster-whisper` + `sounddevice` (with microphone selector, native-rate capture, audio normalization, and automatic CPU fallback), plus realistic **Microsoft Neural** voice replies via `edge-tts` (with offline Windows SAPI fallback and an always-visible **Stop Voice** button on the main window).
- **Hybrid Desktop Control**:
  - **Apps & Windows**: Launch or focus apps by name/alias, Win32 window management, Windows UI Automation inspection/clicking (`uiautomation`), and atomic **`discord_send_dm`** (verifies the target DM window title before sending).
  - **Mouse & Keyboard**: DPI-aware Win32 mouse control (handles negative-X multi-monitor layouts) and clipboard-safe `type_text` for instant multiline typing.
  - **Files, PowerShell & System**: Read/write/list files, run PowerShell, clipboard read/write, media/volume keys, and system stats.
  - **Multi-Monitor Vision**: `list_monitors` and `take_screenshot(window_title=...)` with coordinate grid overlays and automatic `from_screenshot` coordinate mapping.
  - **Browser & MCP Plugins**: Built-in URL open/search/fetch tools plus a live **MCP stdio client** to connect external MCP servers from Settings.
- **Safety & Audit Log**: Configurable confirmation modes (`confirm_risky`, `always_ask`, `auto_low_medium`, `trust_all`), inline **Allow Once / Allow for This Task / Deny** confirmation banner, hard-blocked destructive shell patterns, and JSONL audit logging in `%APPDATA%\OmniPilot\audit.jsonl`.
- **Multi-Model Teamwork (`Team` mode)**: Assign **Planner**, **Executor**, and **Vision Specialist** roles under **Settings → Team Roles** to split complex tasks across multiple models (e.g., cloud planner + local executor), with automatic handoffs and verification.
- **Persistent Conversations, Auto-Updates, Help & Hotkey Picker**: Auto-saved chats (`+ New`, `Export` to Notepad including errors, `Del`), per-conversation learned memory (`remember_note`), automatic GitHub Releases auto-updater, dropdown hotkey pickers with conflict detection, and a built-in **Help** tab defining every button and control.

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
- `dist\OmniPilot-Setup-0.2.3.exe` — per-user Windows installer with Start Menu/Desktop shortcuts, optional launch-on-startup, and uninstaller

## AI Provider Auth & Plan Compatibility

| Provider | Auth Method | Which Plans Work / Stipulations |
|---|---|---|
| **Ollama** | Local (no key) | Free & offline on your PC; requires a local tool-capable model (e.g. `llama3.2`, `qwen2.5-coder`). |
| **LM Studio** | Local (no key) | Free & offline; start the local server on port `1234` and click **Refresh** in Settings. |
| **ChatGPT (Plus / Pro Sign-In)** | Browser OAuth 2.0 + PKCE | **Paid plans only** (Plus, Pro, Business). Uses OpenAI's official `chatgpt.tokens.use.direct` plan-usage scope via the Responses API. **Free ChatGPT accounts are not eligible** for third-party plan-usage sharing. |
| **OpenAI (ChatGPT API Key)** | `OPENAI_API_KEY` | Separate pay-as-you-go API billing at [platform.openai.com](https://platform.openai.com/api-keys). ChatGPT Plus/Pro web subscriptions do not include API credits. |
| **Anthropic (Claude)** | `ANTHROPIC_API_KEY` | **API key only** — consumer subscription OAuth (Free/Pro/Max/Ultra) is **prohibited** in third-party apps (and scraping `~/.claude/` tokens violates ToS). **Pro ($20/mo)** has no API credits; **Max ($100/mo)** and **Ultra ($200/mo)** include monthly Platform API credits when linked in Claude Console. |
| **Google Gemini (AI Studio)** | `GEMINI_API_KEY` | Uses Google's OpenAI-compatible endpoint (`https://generativelanguage.googleapis.com/v1beta/openai`). Free-tier AI Studio keys cover models like `gemini-3.5-flash-lite` / `gemini-helium` (no card; prompts may be used for product improvement). Pro models require **Google Cloud Billing** linked in AI Studio (consumer Google AI Pro/Ultra plans are separate from API billing). |
| **Google Antigravity** | Use Gemini API key | **Official Antigravity OAuth tokens cannot be reused or proxied in third-party apps** (ToS §6). To use Gemini models from OmniPilot alongside Antigravity, use a personal **Google AI Studio `GEMINI_API_KEY`** (free or paid) instead. |
| **Perplexity** | `PERPLEXITY_API_KEY` | Uses Perplexity's OpenAI-compatible Orchestrator API (`https://api.perplexity.ai/orchestrator/v1`); click **Refresh** to load all catalog models (`provider/model`). **API key only** — consumer Perplexity Pro/Max subscriptions do not include API credits (prepaid API billing is separate). |
| **OpenRouter** | `OPENROUTER_API_KEY` | Single pay-as-you-go API key for 100+ cloud models (includes some free models). |

### Local & Cloud Setup Quick Notes

- **Ollama**: Pull a tool-capable model (e.g. `ollama pull llama3.2` or `ollama pull qwen2.5-coder`), then select **Ollama**.
- **LM Studio**: Start the local server on port `1234`, load a model, select **LM Studio**, and click **Refresh** in Settings.
- **ChatGPT Plus / Pro (no API credits needed)**: Select **ChatGPT (Plus / Pro Sign-In)** in **Settings → AI Providers**, click **Sign in with ChatGPT**, approve **"Use your ChatGPT plan"** in your browser, click **Refresh** to load your plan's models, and click **Save**.
- **Google Gemini**: Get a free or paid key at [aistudio.google.com](https://aistudio.google.com/), set `GEMINI_API_KEY` (or paste it in Settings), and select **Google Gemini (AI Studio)**.
- **OpenAI / Anthropic / Perplexity / OpenRouter (API Key)**: Set `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `PERPLEXITY_API_KEY`, or `OPENROUTER_API_KEY` (or paste it in Settings).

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
