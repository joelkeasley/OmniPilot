"""Generate a crisp multi-resolution OmniPilot .ico file for the EXE and installer."""

from pathlib import Path

from PIL import Image, ImageDraw


def build_icon(output_path: Path) -> Path:
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded violet badge matching the tray icon
    margin = 24
    radius = 128
    draw.rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=radius,
        fill=(79, 70, 229, 255),
        outline=(165, 180, 252, 255),
        width=18,
    )

    # Four-point sparkle star (✦) centered cleanly without font dependency
    cx = cy = size // 2
    outer = 152
    inner = 42
    points = [
        (cx, cy - outer),
        (cx + inner, cy - inner),
        (cx + outer, cy),
        (cx + inner, cy + inner),
        (cx, cy + outer),
        (cx - inner, cy + inner),
        (cx - outer, cy),
        (cx - inner, cy - inner),
    ]
    draw.polygon(points, fill=(255, 255, 255, 255))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(output_path, format="ICO", sizes=sizes)
    return output_path


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "assets" / "omnipilot.ico"
    build_icon(out)
    print(f"Generated {out}")
