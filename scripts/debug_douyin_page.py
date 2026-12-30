"""用 Playwright 打开抖音短链并导出页面调试信息。

产物：
    logs/douyin_page.html
    logs/douyin_state.json
    logs/douyin_video_url.txt
    logs/all_requests.txt
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = REPO_ROOT / "logs"
HTML_PATH = LOG_DIR / "douyin_page.html"
STATE_PATH = LOG_DIR / "douyin_state.json"
VIDEO_URL_PATH = LOG_DIR / "douyin_video_url.txt"
ALL_REQUESTS_PATH = LOG_DIR / "all_requests.txt"

VIDEO_URL_MARKERS = ("/aweme/v1/play", "/playwm")

TARGET_URL = "https://v.douyin.com/gA48MIB-hr0/"
NAVIGATION_TIMEOUT_MS = 60_000
NETWORK_IDLE_TIMEOUT_MS = 10_000
STATE_TIMEOUT_MS = 10_000


def _is_video_url(url: str) -> bool:
    """判断响应 URL 是否命中抖音视频播放入口。"""

    return any(marker in url for marker in VIDEO_URL_MARKERS)


def _record_response(
    response: Any,
    all_urls: list[str],
    video_urls: list[str],
) -> None:
    """记录所有 response URL，并额外收集视频 URL，均保持首次出现顺序。"""

    try:
        candidates: list[str] = []
        response_url = getattr(response, "url", None)
        if isinstance(response_url, str) and response_url:
            candidates.append(response_url)
        request = getattr(response, "request", None)
        if request is not None:
            request_url = getattr(request, "url", None)
            if (
                isinstance(request_url, str)
                and request_url
                and request_url not in candidates
            ):
                candidates.append(request_url)
        for url in candidates:
            if url not in all_urls:
                all_urls.append(url)
            if _is_video_url(url) and url not in video_urls:
                video_urls.append(url)
    except Exception:
        # 调试监听不能影响页面加载和后续落盘。
        return


def _save_and_print_all_urls(captured_urls: list[str]) -> None:
    """把捕获到的全部 response URL 写入文本文件并打印到终端。"""

    ALL_REQUESTS_PATH.write_text(
        "".join(f"{url}\n" for url in captured_urls),
        encoding="utf-8",
    )
    print(f"全部 response URL 数量: {len(captured_urls)}")
    print(f"全部 response URL 已保存: {ALL_REQUESTS_PATH}")
    for index, url in enumerate(captured_urls, start=1):
        print(f"response_url[{index}]={url}")


def _save_and_print_video_urls(captured_urls: list[str]) -> None:
    """把捕获到的视频 URL 写入文本文件并打印到终端。"""

    VIDEO_URL_PATH.write_text(
        "".join(f"{url}\n" for url in captured_urls),
        encoding="utf-8",
    )
    print(f"视频流 URL 数量: {len(captured_urls)}")
    print(f"视频流 URL 已保存: {VIDEO_URL_PATH}")
    for index, url in enumerate(captured_urls, start=1):
        print(f"video_url[{index}]={url}")


def _dump_initial_state(page: Any) -> Any:
    """读取 window.__INITIAL_STATE__ 并返回可写入 JSON 的 Python 对象。"""

    state_json = page.evaluate(
        """() => {
            const state = window.__INITIAL_STATE__;
            if (typeof state === "undefined") return null;
            return JSON.stringify(state, (_key, value) =>
                typeof value === "bigint" ? value.toString() : value
            );
        }"""
    )
    if state_json is None:
        return None
    return json.loads(state_json)


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    all_response_urls: list[str] = []
    video_urls: list[str] = []

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                locale="zh-CN",
                viewport={"width": 1440, "height": 900},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            context.on(
                "response",
                lambda response: _record_response(
                    response, all_response_urls, video_urls
                ),
            )
            try:
                response = page.goto(
                    TARGET_URL,
                    wait_until="load",
                    timeout=NAVIGATION_TIMEOUT_MS,
                )

                # 页面 load 后再尽量等待网络和前端渲染稳定；长连接导致超时不算失败。
                try:
                    page.wait_for_load_state(
                        "networkidle", timeout=NETWORK_IDLE_TIMEOUT_MS
                    )
                except PlaywrightTimeoutError:
                    pass

                try:
                    page.wait_for_function(
                        "() => typeof window.__INITIAL_STATE__ !== 'undefined'",
                        timeout=STATE_TIMEOUT_MS,
                    )
                except PlaywrightTimeoutError:
                    pass

                html = page.content()
                HTML_PATH.write_text(html, encoding="utf-8")

                state = _dump_initial_state(page)
                STATE_PATH.write_text(
                    json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )

                video_srcs = page.eval_on_selector_all(
                    "video",
                    "videos => videos.map(video => video.getAttribute('src'))",
                )

                status = response.status if response is not None else "无响应"
                try:
                    title = page.title()
                except Exception:
                    title = ""

                print(f"目标 URL: {TARGET_URL}")
                print(f"最终 URL: {page.url}")
                print(f"HTTP 状态码: {status}")
                print(f"页面标题: {title}")
                print(f"HTML 已保存: {HTML_PATH}")
                print(f"状态已保存: {STATE_PATH}")
                print(f"video 标签数量: {len(video_srcs)}")
                for index, src in enumerate(video_srcs, start=1):
                    print(f"video[{index}] src={src!r}")
                _save_and_print_all_urls(all_response_urls)
                _save_and_print_video_urls(video_urls)
                return 0
            finally:
                context.close()
                browser.close()
    except Exception as exc:
        _save_and_print_all_urls(all_response_urls)
        _save_and_print_video_urls(video_urls)
        print(
            json.dumps(
                {
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
