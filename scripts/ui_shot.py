"""用 Playwright 截图验收 Web 页面（本机服务需已在 5178 端口运行）。"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:5178"
OUT = Path(__file__).resolve().parent.parent / "logs" / "ui"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 940}, device_scale_factor=2)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUT / "01-empty.png"))

        items = page.locator(".note-item")
        if items.count() == 0:
            print("笔记库为空，跳过详情截图")
        else:
            items.first.click()
            page.wait_for_selector(".note-detail", timeout=15000)
            page.wait_for_timeout(900)
            page.screenshot(path=str(OUT / "02-note.png"))
            page.screenshot(path=str(OUT / "03-note-full.png"), full_page=True)

        console_errors = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(800)
        print("console errors:", console_errors or "none")
        browser.close()
    print("screenshots ->", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
