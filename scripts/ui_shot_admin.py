"""截图验收：设置抽屉（大模型 / 标签）、笔记修订对比。"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:5178"
OUT = Path(__file__).resolve().parent.parent / "logs" / "ui"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 940}, device_scale_factor=2)
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_timeout(800)

        page.get_by_role("button", name="设置").click()
        page.wait_for_selector(".sheet")
        page.wait_for_timeout(700)
        page.screenshot(path=str(OUT / "04-settings-llm.png"))

        page.get_by_role("button", name="分类").click()
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / "09-settings-cats.png"))
        page.get_by_role("button", name="标签", exact=True).click()
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / "05-settings-tags.png"))

        page.get_by_role("button", name="术语表").click()
        page.wait_for_selector(".preview-box")
        page.get_by_role("button", name="预览替换").click()
        page.wait_for_selector(".preview-result")
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "08-settings-terms.png"))
        print("preview:", page.locator(".preview-result").inner_text()[:160].replace("\n", " | "))

        page.get_by_role("button", name="路径与参数").click()
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / "06-settings-paths.png"))
        page.get_by_role("button", name="关闭").click()

        items = page.locator(".note-item")
        if items.count():
            items.first.click()
            page.wait_for_selector(".note-detail")
            page.wait_for_timeout(700)
            toggle = page.get_by_role("button", name="修订历史")
            if toggle.count():
                toggle.first.click()
                page.wait_for_timeout(400)
                rows = page.locator(".revisions .row")
                # 用最旧的一版来对比，diff 才有内容（最新一版通常和当前一致）
                rows.nth(rows.count() - 1).get_by_role("button", name="对比现在").click()
                page.wait_for_selector(".diff")
                page.wait_for_timeout(600)
                page.screenshot(path=str(OUT / "07-revisions.png"))
                print("diff text:", page.locator(".diff").inner_text()[:200].replace("\n", " | "))
            else:
                print("没有修订历史区块")
        print("console errors:", errors or "none")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
