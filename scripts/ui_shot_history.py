r"""任务历史面板的截图验收。

用法：
    py scripts\ui_shot_history.py                 # 默认 http://127.0.0.1:5178
    py scripts\ui_shot_history.py http://127.0.0.1:5182
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "logs" / "ui"


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5178"
    OUT.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 940}, device_scale_factor=2)
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.goto(base, wait_until="networkidle")
        page.wait_for_timeout(800)

        page.get_by_role("button", name="任务历史").click()
        page.wait_for_selector(".task-row", timeout=15000)
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "10-task-history.png"))
        print("行数:", page.locator(".task-row").count())

        page.get_by_role("button", name="命令行").click()
        page.wait_for_timeout(700)
        page.screenshot(path=str(OUT / "11-task-history-cli.png"))
        print("命令行过滤后行数:", page.locator(".task-row").count())

        page.get_by_role("button", name="失败").click()
        page.wait_for_timeout(700)
        print("失败过滤后行数:", page.locator(".task-row").count())
        print("空态文案可见:", page.locator("text=这一组筛选下还没有任务").count() > 0)
        browser.close()

    print("console errors:", errors or "none")
    print("screenshots ->", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
