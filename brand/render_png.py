"""Render the PNG variants in brand/png from the SVG sources (development tool).

    python3 brand/render_png.py      # needs: pip install playwright && playwright install chromium

The SVGs are the source of truth; re-run this after changing one.
"""
import base64
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
OUT = HERE / "png"
# (source, output, width, height, background)
JOBS = [(f"logo-mark.svg", f"logo-mark-{n}.png", n, n, None) for n in (16, 32, 48, 64, 128, 256, 512)]
JOBS += [
    ("logo-mark-light.svg", "logo-mark-light-256.png", 256, 256, None),
    ("logo-mark-mono.svg", "logo-mark-mono-256.png", 256, 256, None),
    ("favicon.svg", "favicon-32.png", 32, 32, None),
    ("favicon.svg", "favicon-192.png", 192, 192, None),
    ("favicon.svg", "apple-touch-icon.png", 180, 180, None),
    ("logo.svg", "logo-dark-912.png", 912, 160, "#0A0A0A"),
    ("logo-light.svg", "logo-light-912.png", 912, 160, "#FFFFFF"),
    ("logo.svg", "logo-transparent-912.png", 912, 160, None),
]

with sync_playwright() as p:
    browser = p.chromium.launch()
    OUT.mkdir(exist_ok=True)
    for source, output, width, height, background in JOBS:
        page = browser.new_page(viewport={"width": width, "height": height})
        bg = background or "transparent"
        page.set_content(f'<html><body style="margin:0;background:{bg}">'
                         f'<img src="data:image/svg+xml;base64,{base64.b64encode((HERE / source).read_bytes()).decode()}" style="width:{width}px;height:{height}px;display:block">'
                         "</body></html>")
        page.wait_for_load_state("networkidle")
        page.screenshot(path=str(OUT / output), omit_background=background is None)
        page.close()
    browser.close()
print(f"wrote {len(JOBS)} files to {OUT}")
