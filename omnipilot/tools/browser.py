"""Lightweight browser and web helpers (open URL, search, extract page text)."""

from __future__ import annotations

import html
import re
import urllib.parse
import webbrowser

import httpx

from omnipilot.safety import RiskLevel
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec


def _strip_html(raw: str) -> str:
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def open_url(url: str) -> ToolResult:
    target = url.strip()
    if not target:
        return ToolResult(ok=False, error="URL is empty.")
    if not re.match(r"^https?://", target, flags=re.IGNORECASE):
        target = "https://" + target
    webbrowser.open(target)
    return ToolResult(ok=True, data=f"Opened {target} in default browser.")


def web_search(query: str) -> ToolResult:
    encoded = urllib.parse.quote_plus(query.strip())
    url = f"https://duckduckgo.com/?q={encoded}"
    webbrowser.open(url)
    return ToolResult(ok=True, data=f"Opened web search for '{query}'.")


def fetch_webpage_text(url: str, max_chars: int = 5000) -> ToolResult:
    target = url.strip()
    if not re.match(r"^https?://", target, flags=re.IGNORECASE):
        target = "https://" + target
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(target, headers={"User-Agent": "OmniPilot/0.1"})
        resp.raise_for_status()
        text = _strip_html(resp.text)
        return ToolResult(ok=True, data={"url": target, "text": text[:max_chars]})
    except httpx.HTTPError as exc:
        return ToolResult(ok=False, error=f"Failed to fetch {target}: {exc}")


def register_browser_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="open_url",
            description="Open a website URL in the user's default browser.",
            parameters={
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
            handler=open_url,
            risk=RiskLevel.LOW,
            category="browser",
        )
    )
    registry.register(
        ToolSpec(
            name="web_search",
            description="Search the web in the user's default browser.",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
            handler=web_search,
            risk=RiskLevel.LOW,
            category="browser",
        )
    )
    registry.register(
        ToolSpec(
            name="fetch_webpage_text",
            description="Fetch and extract readable plain text from a URL.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "max_chars": {"type": "integer", "default": 5000},
                },
                "required": ["url"],
            },
            handler=fetch_webpage_text,
            risk=RiskLevel.LOW,
            category="browser",
        )
    )
