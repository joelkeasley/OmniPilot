"""Screen capture, multi-monitor awareness, and coordinate mapping tools."""

from __future__ import annotations

import base64
import ctypes
import io
import sys
from dataclasses import dataclass
from typing import Any

from omnipilot.providers.base import ImageAttachment
from omnipilot.safety import RiskLevel
from omnipilot.tools.base import ToolRegistry, ToolResult, ToolSpec


@dataclass
class ScreenshotTransform:
    """Maps coordinates from the most recently captured screenshot back to virtual screen pixels."""

    origin_x: int
    origin_y: int
    orig_width: int
    orig_height: int
    img_width: int
    img_height: int

    @property
    def scale_x(self) -> float:
        return self.orig_width / max(1, self.img_width)

    @property
    def scale_y(self) -> float:
        return self.orig_height / max(1, self.img_height)

    def to_screen(self, x: int | float, y: int | float) -> tuple[int, int]:
        sx = int(round(self.origin_x + float(x) * self.scale_x))
        sy = int(round(self.origin_y + float(y) * self.scale_y))
        return sx, sy


_LAST_TRANSFORM: ScreenshotTransform | None = None


def ensure_dpi_awareness() -> None:
    """Ensure Windows reports physical pixels consistently across Win32, mss, and cursor APIs."""
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def get_last_screenshot_transform() -> ScreenshotTransform | None:
    return _LAST_TRANSFORM


def set_last_screenshot_transform(transform: ScreenshotTransform | None) -> None:
    global _LAST_TRANSFORM
    _LAST_TRANSFORM = transform


def list_monitors() -> ToolResult:
    try:
        import mss

        ensure_dpi_awareness()
        with mss.mss() as sct:
            monitors = [
                {
                    "index": idx,
                    "role": "all_combined" if idx == 0 else ("primary" if idx == 1 else f"monitor_{idx}"),
                    "left": m["left"],
                    "top": m["top"],
                    "width": m["width"],
                    "height": m["height"],
                }
                for idx, m in enumerate(sct.monitors)
            ]
        return ToolResult(ok=True, data=monitors)
    except ImportError:
        return ToolResult(ok=False, error="mss is required to list monitors.")
    except Exception as exc:
        return ToolResult(ok=False, error=f"Failed to list monitors: {exc}")


def _capture_region(
    region: dict[str, int],
    max_width: int = 1280,
    quality: int = 82,
    draw_grid: bool = True,
) -> tuple[ImageAttachment, ScreenshotTransform, str]:
    import mss
    from PIL import Image, ImageDraw

    ensure_dpi_awareness()
    with mss.mss() as sct:
        shot = sct.grab(region)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    orig_w, orig_h = img.size
    if orig_w > max_width:
        scale = max_width / orig_w
        img = img.resize((max_width, max(1, int(round(orig_h * scale)))), Image.Resampling.LANCZOS)

    img_w, img_h = img.size
    transform = ScreenshotTransform(
        origin_x=int(region["left"]),
        origin_y=int(region["top"]),
        orig_width=orig_w,
        orig_height=orig_h,
        img_width=img_w,
        img_height=img_h,
    )
    set_last_screenshot_transform(transform)

    # Light coordinate grid makes it far easier for vision models to read exact (x, y) image pixels.
    if draw_grid and img_w >= 400 and img_h >= 240:
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        step = 200
        for gx in range(step, img_w, step):
            draw.line([(gx, 0), (gx, img_h)], fill=(99, 102, 241, 55), width=1)
            draw.text((gx + 3, 4), str(gx), fill=(199, 210, 254, 190))
        for gy in range(step, img_h, step):
            draw.line([(0, gy), (img_w, gy)], fill=(99, 102, 241, 55), width=1)
            draw.text((4, gy + 2), str(gy), fill=(199, 210, 254, 190))
        img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    meta = (
        f"Captured region left={transform.origin_x}, top={transform.origin_y}, "
        f"size={orig_w}x{orig_h}; image_size={img_w}x{img_h} JPEG "
        f"(pass image pixel coordinates with from_screenshot=true to mouse_click/mouse_move)."
    )
    return ImageAttachment(mime_type="image/jpeg", base64_data=encoded), transform, meta


def find_monitor_index_for_point(x: int, y: int, monitors: list[dict[str, Any]]) -> int:
    """Return the 1-based mss monitor index containing virtual desktop point (x, y), else 1."""
    for idx in range(1, len(monitors)):
        m = monitors[idx]
        left = int(m["left"])
        top = int(m["top"])
        if left <= x < left + int(m["width"]) and top <= y < top + int(m["height"]):
            return idx
    return 1 if len(monitors) > 1 else 0


def _get_cursor_pos() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        pt = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def capture_screen_attachment(
    monitor_index: int = 1,
    max_width: int = 1280,
    quality: int = 82,
    window_title: str = "",
    monitor_at_point: tuple[int, int] | None = None,
    monitor_at_cursor: bool = False,
    draw_grid: bool = True,
) -> tuple[ImageAttachment, str]:
    """Capture a monitor or specific window screenshot and return JPEG ImageAttachment + metadata."""
    import mss

    ensure_dpi_awareness()
    if window_title:
        from omnipilot.tools.apps_windows import _match_window

        match = _match_window(window_title)
        if not match:
            raise ValueError(f"No visible window matching '{window_title}'.")
        b = match["bounds"]
        region = {
            "left": int(b["left"]),
            "top": int(b["top"]),
            "width": max(1, int(b["width"])),
            "height": max(1, int(b["height"])),
        }
        attachment, _transform, meta = _capture_region(
            region, max_width=max_width, quality=quality, draw_grid=draw_grid
        )
        return attachment, f"Window '{match['title']}': {meta}"

    with mss.mss() as sct:
        monitors = sct.monitors
        pt = monitor_at_point
        if pt is None and monitor_at_cursor:
            pt = _get_cursor_pos()
        if pt is not None:
            idx = find_monitor_index_for_point(pt[0], pt[1], monitors)
        else:
            idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
        region = dict(monitors[idx])
    attachment, _transform, meta = _capture_region(
        region, max_width=max_width, quality=quality, draw_grid=draw_grid
    )
    label = f"Monitor {idx}" if idx > 0 else "All monitors"
    return attachment, f"{label}: {meta}"


def take_screenshot(monitor_index: int = 1, window_title: str = "") -> ToolResult:
    try:
        attachment, meta = capture_screen_attachment(
            monitor_index=monitor_index,
            window_title=window_title,
        )
        t = get_last_screenshot_transform()
        return ToolResult(
            ok=True,
            data={
                "summary": meta,
                "origin_x": t.origin_x if t else 0,
                "origin_y": t.origin_y if t else 0,
                "image_size": [t.img_width, t.img_height] if t else [],
                "screen_size": [t.orig_width, t.orig_height] if t else [],
                "tip": "To click anything visible in this image, call mouse_click(x, y, from_screenshot=true) using the image pixel coordinates (0..width, 0..height).",
            },
            image=attachment,
        )
    except ImportError:
        return ToolResult(ok=False, error="mss and Pillow are required for screenshots.")
    except Exception as exc:
        return ToolResult(ok=False, error=f"Screenshot failed: {exc}")


def register_vision_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="list_monitors",
            description="List all connected monitors with their virtual desktop coordinates (left, top, width, height).",
            parameters={"type": "object", "properties": {}},
            handler=list_monitors,
            risk=RiskLevel.LOW,
            category="vision",
        )
    )
    registry.register(
        ToolSpec(
            name="take_screenshot",
            description=(
                "Capture a specific window (recommended — works on ANY monitor including negative-X second monitors) "
                "or a full monitor. Includes a coordinate grid; pass image coordinates directly to "
                "mouse_click(..., from_screenshot=true) for accurate clicking."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "monitor_index": {
                        "type": "integer",
                        "description": "1 for primary monitor, 2 for second monitor, 0 for all monitors combined. Ignored if window_title is set.",
                        "default": 1,
                    },
                    "window_title": {
                        "type": "string",
                        "description": "Optional partial window title (e.g. 'Discord') to capture just that window at high clarity.",
                        "default": "",
                    },
                },
            },
            handler=take_screenshot,
            risk=RiskLevel.LOW,
            category="vision",
        )
    )
