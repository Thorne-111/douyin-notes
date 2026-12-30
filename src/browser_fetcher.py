"""Playwright 真机抓取：用真浏览器执行抖音反爬 JS，再从渲染后的页面取元数据。

纯 requests 拿到的是反爬空壳页（_$jsvmprt 浏览器指纹检测），
本模块起一个无头 Chromium，让它跑完反爬 JS、等页面真实渲染，
然后优先从内嵌 JSON（RENDER_DATA / __INITIAL_STATE__）取，取不到再退 DOM。

所有异常都转成结构化错误对象，绝不向外抛栈。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping

from .errors import (
    BROWSER_ERROR,
    INVALID_AWEME_ID,
    METADATA_NOT_FOUND,
    PAGE_TEXT_NOT_FOUND,
    error_result,
)
from .fetcher import _json_documents, parse_metadata_from_html


logger = logging.getLogger(__name__)
_AWEME_ID_RE = re.compile(r"^[0-9]+$")
_MAX_PAGE_TEXT = 12000
_MAX_SECTION_ITEMS = 30
_MAX_ITEM_LENGTH = 500
_INITIAL_RENDER_WAIT_MS = 2000
_NETWORK_IDLE_TIMEOUT_MS = 15000
_EXPAND_CLICK_TIMEOUT_MS = 5000
# 兜底分支里取「作者」的等待上限：抖音视频页通常没有 meta[name=author]，
# 用 Playwright 默认 30s 等于每条都白等半分钟（ADR-0004 已明确不把作者当必需信息）。
_AUTHOR_LOOKUP_TIMEOUT_MS = 1500
_COMMENT_SCROLL_STEPS = 2
_COMMENT_SCROLL_DELTA_Y = 1000
_COMMENT_SCROLL_INTERVAL_MS = 1000
_CAPTION_KEY_MARKERS = (
    "caption_info",
    "caption_list",
    "captions",
    "caption_content",
    "subtitle",
    "subtitles",
    "cla_info",
    "ocr",
)
_CAPTION_CONTAINER_KEYS = {
    "lines",
    "items",
    "data",
    "sentences",
    "utterances",
    "list",
}
_CAPTION_TEXT_KEYS = (
    "text",
    "content",
    "caption_content",
    "captionContent",
    "subtitle",
    "sentence",
    "utterance",
    "value",
)
_COMMENT_CONTAINER_KEYS = {
    "comments",
    "comment_list",
    "commentlist",
    "comment_list_data",
    "top_comments",
    "hot_comments",
    "comment_items",
}
_COMMENT_TEXT_KEYS = (
    "text",
    "content",
    "comment_text",
    "commentText",
)
_SUBTITLE_SELECTORS = (
    '[data-e2e="video-desc"]',
    '[data-e2e*="subtitle"]',
    '[data-e2e*="caption"]',
    '[class*="subtitle"]',
    '[class*="Subtitle"]',
)
_COMMENT_SELECTORS = (
    '[data-e2e="comment-list"]',
    '[data-e2e="comment-item"]',
    '[data-e2e*="comment-item"]',
    '[data-e2e*="commentItem"]',
    '[class*="comment-list"]',
    '[class*="comment-item"]',
    '[class*="commentItem"]',
)
# 拦媒体流时才需要的启动参数：无头 Chromium 默认不允许自动播放，视频不播就没有音频请求。
_MEDIA_LAUNCH_ARGS = ("--autoplay-policy=no-user-gesture-required", "--mute-audio")
_MEDIA_WAIT_STEP_MS = 500
_COOKIE_DOMAIN = ".douyin.com"


def _aweme_url(aweme_id: str) -> str:
    return f"https://www.douyin.com/video/{aweme_id}"


def _dom_video_url(page: Any) -> str:
    """Read a rendered video source when embedded JSON omitted its URL."""

    try:
        for selector in ("video", "video source"):
            locator = page.locator(selector)
            count = locator.count()
            if not count:
                continue
            for index in range(min(count, 5)):
                element = locator.first if count == 1 else locator.nth(index)
                candidate = ""
                try:
                    candidate = element.evaluate(
                        "(node) => node.currentSrc || node.src || "
                        "node.getAttribute('src') || node.getAttribute('data-src') || ''"
                    )
                except Exception as exc:
                    logger.debug("读取 video.src 失败，回退 getAttribute：%s", exc)
                    candidate = element.get_attribute("src") or ""
                if isinstance(candidate, str):
                    candidate = candidate.strip()
                    if candidate.startswith(("http://", "https://")):
                        return candidate
    except Exception as exc:
        logger.warning("从 DOM 读取视频地址失败：%s", exc)
    return ""


def _clean_line(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()


def _append_unique(
    target: list[str],
    value: Any,
    *,
    excluded: set[str] | None = None,
) -> None:
    text = _clean_line(value)
    if not text or text in target:
        return
    if excluded and text in excluded:
        return
    item = text[:_MAX_ITEM_LENGTH]
    if item and item not in target:
        target.append(item)


def _append_multiline(
    target: list[str],
    value: Any,
    *,
    excluded: set[str] | None = None,
) -> None:
    if not isinstance(value, str):
        return
    for line in value.splitlines():
        _append_unique(target, line, excluded=excluded)
        if len(target) >= _MAX_SECTION_ITEMS * 2:
            return


def _caption_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _CAPTION_KEY_MARKERS)


def _comment_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _COMMENT_CONTAINER_KEYS or lowered.endswith("_comments")


def _collect_caption_value(
    value: Any,
    output: list[str],
    *,
    depth: int = 0,
    excluded: set[str],
) -> None:
    if depth > 8 or len(output) >= _MAX_SECTION_ITEMS:
        return
    if isinstance(value, str):
        _append_multiline(output, value, excluded=excluded)
        return
    if isinstance(value, list):
        for item in value:
            _collect_caption_value(item, output, depth=depth + 1, excluded=excluded)
        return
    if not isinstance(value, dict):
        return
    for key in _CAPTION_TEXT_KEYS:
        if key not in value:
            continue
        nested = value[key]
        if isinstance(nested, str):
            _append_multiline(output, nested, excluded=excluded)
        else:
            _collect_caption_value(nested, output, depth=depth + 1, excluded=excluded)
    for key, nested in value.items():
        lowered = key.lower()
        if lowered in _CAPTION_TEXT_KEYS:
            continue
        if lowered in _CAPTION_CONTAINER_KEYS or _caption_key(lowered):
            _collect_caption_value(nested, output, depth=depth + 1, excluded=excluded)


def _collect_comment_value(
    value: Any,
    output: list[str],
    *,
    depth: int = 0,
    excluded: set[str],
) -> None:
    if depth > 6 or len(output) >= _MAX_SECTION_ITEMS:
        return
    if isinstance(value, str):
        _append_multiline(output, value, excluded=excluded)
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                _append_multiline(output, item, excluded=excluded)
            elif isinstance(item, dict):
                found = False
                for key in _COMMENT_TEXT_KEYS:
                    candidate = item.get(key)
                    if isinstance(candidate, str) and candidate.strip():
                        _append_multiline(output, candidate, excluded=excluded)
                        found = True
                        break
                    if isinstance(candidate, dict):
                        for nested_key in _COMMENT_TEXT_KEYS:
                            _append_multiline(
                                output,
                                candidate.get(nested_key),
                                excluded=excluded,
                            )
                        found = True
                        break
                if not found:
                    _collect_comment_value(item, output, depth=depth + 1, excluded=excluded)
            if len(output) >= _MAX_SECTION_ITEMS:
                return
        return
    if not isinstance(value, dict):
        return
    for key in _COMMENT_TEXT_KEYS:
        nested = value.get(key)
        if isinstance(nested, str):
            _append_multiline(output, nested, excluded=excluded)
        elif isinstance(nested, dict):
            _collect_comment_value(nested, output, depth=depth + 1, excluded=excluded)
    for key, nested in value.items():
        lowered = key.lower()
        if lowered in _COMMENT_TEXT_KEYS:
            continue
        if lowered in {"comments", "comment_list", "items", "data", "list"} or _comment_key(lowered):
            _collect_comment_value(nested, output, depth=depth + 1, excluded=excluded)


def _scan_node_for_sections(
    value: Any,
    *,
    subtitles: list[str],
    comments: list[str],
    excluded: set[str],
    depth: int = 0,
    visited: int = 0,
) -> int:
    if depth > 10 or visited > 20000 or len(subtitles) >= _MAX_SECTION_ITEMS and len(comments) >= _MAX_SECTION_ITEMS:
        return visited
    visited += 1
    if isinstance(value, dict):
        for key, nested in value.items():
            lowered = key.lower()
            if _caption_key(lowered):
                _collect_caption_value(nested, subtitles, excluded=excluded)
            if _comment_key(lowered):
                _collect_comment_value(nested, comments, excluded=excluded)
            if lowered in {
                "author",
                "author_info",
                "statistics",
                "stats",
                "music",
                "recommendations",
                "related",
            }:
                continue
            visited = _scan_node_for_sections(
                nested,
                subtitles=subtitles,
                comments=comments,
                excluded=excluded,
                depth=depth + 1,
                visited=visited,
            )
    elif isinstance(value, list):
        for item in value:
            visited = _scan_node_for_sections(
                item,
                subtitles=subtitles,
                comments=comments,
                excluded=excluded,
                depth=depth + 1,
                visited=visited,
            )
    return visited


def _matching_nodes(document: Any, aweme_id: str) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    stack = [document]
    visited = 0
    while stack and visited < 100000:
        current = stack.pop()
        visited += 1
        if isinstance(current, dict):
            raw_id = current.get("aweme_id") or current.get("awemeId") or current.get("id")
            if isinstance(raw_id, int) and not isinstance(raw_id, bool):
                raw_id = str(raw_id)
            if isinstance(raw_id, str) and raw_id.strip() == aweme_id:
                matches.append(current)
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))
    return matches


def _node_score(node: dict[str, Any]) -> int:
    score = 0
    for key in ("title", "desc", "video", "statistics", "comments", "comment_list"):
        value = node.get(key)
        if value not in (None, "", [], {}):
            score += 1
    return score


def _sections_from_documents(
    documents: list[Any],
    metadata: dict[str, Any],
    aweme_id: str,
) -> tuple[list[str], list[str]]:
    subtitles: list[str] = []
    comments: list[str] = []
    excluded: set[str] = set()
    for field in ("title", "desc"):
        value = metadata.get(field)
        if isinstance(value, str):
            for line in value.splitlines():
                normalized = _clean_line(line)
                if normalized:
                    excluded.add(normalized)

    candidates: list[dict[str, Any]] = []
    for document in documents:
        candidates.extend(_matching_nodes(document, aweme_id))
    if candidates:
        best = max(candidates, key=_node_score)
        _scan_node_for_sections(
            best,
            subtitles=subtitles,
            comments=comments,
            excluded=excluded,
        )
    return subtitles[:_MAX_SECTION_ITEMS], comments[:_MAX_SECTION_ITEMS]


def _locator_texts(page: Any, selectors: tuple[str, ...]) -> list[str]:
    collected: list[str] = []
    for selector in selectors:
        try:
            locator = page.locator(selector)
        except Exception as exc:
            logger.warning("定位页面文本失败（selector=%s）：%s", selector, exc)
            continue
        try:
            values = locator.all_inner_texts()
        except Exception as exc:
            logger.warning(
                "批量读取页面文本失败（selector=%s），尝试逐项读取：%s",
                selector,
                exc,
            )
            values = []
            try:
                count = locator.count()
                for index in range(min(count, _MAX_SECTION_ITEMS)):
                    element = locator.nth(index)
                    if hasattr(element, "inner_text"):
                        values.append(element.inner_text())
                    elif hasattr(element, "text_content"):
                        values.append(element.text_content())
            except Exception as fallback_exc:
                logger.warning(
                    "逐项读取页面文本失败（selector=%s）：%s",
                    selector,
                    fallback_exc,
                )
                continue
        if not isinstance(values, list):
            logger.warning("页面文本读取结果不是列表（selector=%s）", selector)
            continue
        for value in values:
            if isinstance(value, str):
                collected.append(value)
    return collected


def _dom_page_sections(page: Any, metadata: dict[str, Any]) -> tuple[list[str], list[str]]:
    excluded: set[str] = set()
    for field in ("title", "desc"):
        value = metadata.get(field)
        if isinstance(value, str):
            for line in value.splitlines():
                normalized = _clean_line(line)
                if normalized:
                    excluded.add(normalized)

    subtitles: list[str] = []
    for value in _locator_texts(page, _SUBTITLE_SELECTORS):
        _append_multiline(subtitles, value, excluded=excluded)
        if len(subtitles) >= _MAX_SECTION_ITEMS:
            break

    comments: list[str] = []
    for value in _locator_texts(page, _COMMENT_SELECTORS):
        _append_multiline(comments, value, excluded=excluded)
        if len(comments) >= _MAX_SECTION_ITEMS:
            break
    return subtitles[:_MAX_SECTION_ITEMS], comments[:_MAX_SECTION_ITEMS]


def _format_page_text(
    metadata: dict[str, Any],
    subtitles: list[str],
    comments: list[str],
) -> str:
    sections: list[str] = []
    title = _clean_line(metadata.get("title"))
    desc = metadata.get("desc")
    desc = desc.strip() if isinstance(desc, str) else ""
    if title:
        sections.append(f"标题：{title}")
    if desc:
        sections.append(f"描述：{desc}")
    if subtitles:
        sections.append("字幕：\n" + "\n".join(subtitles))
    if comments:
        sections.append("评论区：\n" + "\n".join(comments))
    return "\n\n".join(sections).strip()[:_MAX_PAGE_TEXT].rstrip()


def extract_page_text_from_html(page_html: str, aweme_id: str) -> str:
    """Extract title, description, subtitles and comments from embedded JSON."""

    try:
        if not isinstance(page_html, str) or not page_html.strip():
            return ""
        metadata = parse_metadata_from_html(page_html, aweme_id)
        if not isinstance(metadata, dict) or not metadata.get("ok"):
            return ""
        documents, _ = _json_documents(page_html)
        subtitles, comments = _sections_from_documents(documents, metadata, aweme_id)
        return _format_page_text(metadata, subtitles, comments)
    except Exception as exc:
        logger.warning("从离线 HTML 提取页面文本失败：%s", exc)
        return ""


def _initial_state_value(page: Any) -> dict[str, Any] | None:
    try:
        state = page.evaluate("() => window.__INITIAL_STATE__ || null")
    except Exception as exc:
        logger.warning("读取 window.__INITIAL_STATE__ 失败：%s", exc)
        return None
    return state if isinstance(state, dict) else None


def _metadata_from_state(state: dict[str, Any], aweme_id: str) -> dict[str, Any] | None:
    try:
        serialized = json.dumps(state, ensure_ascii=False, default=str).replace("<", "\\u003c")
        wrapped = f"<script type='application/json'>{serialized}</script>"
        result = parse_metadata_from_html(wrapped, aweme_id)
        return result if isinstance(result, dict) and result.get("ok") else None
    except Exception as exc:
        logger.warning("解析运行时 __INITIAL_STATE__ 失败：%s", exc)
        return None


def _initial_state_metadata(page: Any, aweme_id: str) -> dict[str, Any] | None:
    """Parse the live JS state so non-JSON tokens such as undefined do not block it."""

    state = _initial_state_value(page)
    if state is None:
        return None
    return _metadata_from_state(state, aweme_id)


def _wait_for_page_ready(page: Any) -> None:
    """先给前端渲染固定时间，再在有限时间内等待网络空闲。"""

    try:
        page.wait_for_timeout(_INITIAL_RENDER_WAIT_MS)
    except Exception as exc:
        logger.warning("页面导航后的 %dms 硬等待失败，继续抓取：%s", _INITIAL_RENDER_WAIT_MS, exc)

    try:
        page.wait_for_load_state("networkidle", timeout=_NETWORK_IDLE_TIMEOUT_MS)
    except Exception as exc:
        logger.warning(
            "等待 networkidle 失败或超时（timeout=%dms），继续抓取：%s",
            _NETWORK_IDLE_TIMEOUT_MS,
            exc,
        )


def _try_click_expand(locator: Any, source: str) -> bool:
    try:
        count = locator.count()
    except Exception as exc:
        logger.warning("检查展开按钮失败（source=%s）：%s", source, exc)
        return False
    if not count:
        return False
    try:
        locator.first.click(timeout=_EXPAND_CLICK_TIMEOUT_MS)
        logger.info("已点击展开按钮（source=%s）", source)
        return True
    except Exception as exc:
        logger.warning("点击展开按钮失败（source=%s），继续尝试兜底：%s", source, exc)
        return False


def _expand_description(page: Any) -> bool:
    """优先按按钮角色查找“展开”，失败后回退到文本定位。"""

    try:
        role_locator = page.get_by_role("button", name=re.compile("展开"))
    except Exception as exc:
        logger.warning("按 role 查找展开按钮失败，尝试文本兜底：%s", exc)
    else:
        if _try_click_expand(role_locator, "role"):
            return True

    try:
        text_locator = page.locator("text=展开")
    except Exception as exc:
        logger.warning("按文本查找展开按钮失败：%s", exc)
    else:
        if _try_click_expand(text_locator, "text"):
            return True

    logger.warning("未找到或未能点击展开按钮，继续抓取页面文本")
    return False


def _scroll_comments(page: Any) -> None:
    """向下滚动两轮并间隔等待，触发评论区懒加载。"""

    for attempt in range(1, _COMMENT_SCROLL_STEPS + 1):
        try:
            page.mouse.wheel(0, _COMMENT_SCROLL_DELTA_Y)
        except Exception as exc:
            logger.warning(
                "滚动页面触发评论懒加载失败（第 %d/%d 次）：%s",
                attempt,
                _COMMENT_SCROLL_STEPS,
                exc,
            )
        try:
            page.wait_for_timeout(_COMMENT_SCROLL_INTERVAL_MS)
        except Exception as exc:
            logger.warning(
                "滚动后等待评论加载失败（第 %d/%d 次）：%s",
                attempt,
                _COMMENT_SCROLL_STEPS,
                exc,
            )


def _add_cookies(context: Any, cookies: Mapping[str, str]) -> None:
    """把 config.yml 里的 cookie 字段注入浏览器上下文，域固定为 .douyin.com。"""

    payload: list[dict[str, Any]] = []
    for name, value in cookies.items():
        if not name or value in (None, ""):
            continue
        payload.append(
            {
                "name": str(name),
                "value": str(value),
                "domain": _COOKIE_DOMAIN,
                "path": "/",
            }
        )
    if not payload:
        return
    try:
        context.add_cookies(payload)
        logger.info("已注入 %d 条 cookie", len(payload))
    except Exception as exc:
        logger.warning("注入 cookie 失败，按匿名态继续：%s", exc)


def _start_playback(page: Any, collector: Any, wait_ms: int = 8000) -> bool:
    """触发视频播放，让浏览器真的去请求音频流；拿到音频地址就提前收工。"""

    deadline = wait_ms
    try:
        page.evaluate(
            """() => {
                const v = document.querySelector('video');
                if (!v) return false;
                v.muted = true;
                const p = v.play();
                if (p && typeof p.catch === 'function') p.catch(() => {});
                return true;
            }"""
        )
    except Exception as exc:
        logger.warning("触发视频播放失败，媒体流可能取不到：%s", exc)

    waited = 0
    while waited < deadline:
        try:
            page.wait_for_timeout(_MEDIA_WAIT_STEP_MS)
        except Exception:
            break
        waited += _MEDIA_WAIT_STEP_MS
        try:
            if collector.has_audio():
                logger.info("已拦到音频流（等待 %dms）", waited)
                return True
        except Exception as exc:
            logger.debug("检查媒体收集器失败：%s", exc)
            break
    logger.warning("等待 %dms 仍未拦到音频流", waited)
    return False


def fetch_metadata_via_browser(
    aweme_id: str,
    *,
    headless: bool = True,
    timeout_ms: int = 30000,
    media_collector: Any = None,
    cookies: Mapping[str, str] | None = None,
    media_wait_ms: int = 8000,
) -> dict[str, Any]:
    """起无头浏览器访问作品页，返回元数据或结构化错误。

    ``media_collector`` 传入带 ``on_response``/``has_audio`` 的收集器时，
    同一次会话内额外拦截音频流地址（避免为抓流再开一次浏览器）。
    ``cookies`` 用于带登录态访问；不传则匿名。
    headless=False 时可肉眼看到浏览器打开过程（调试用）。
    """

    try:
        if not isinstance(aweme_id, str) or not _AWEME_ID_RE.fullmatch(aweme_id.strip()):
            return error_result(INVALID_AWEME_ID, "作品 ID 必须是非空数字串")

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            logger.error("未安装 playwright，无法真机抓取：%s", exc)
            return error_result(BROWSER_ERROR, "未安装 playwright，无法真机抓取")

        url = _aweme_url(aweme_id)
        launch_kwargs: dict[str, Any] = {"headless": headless}
        if media_collector is not None:
            launch_kwargs["args"] = list(_MEDIA_LAUNCH_ARGS)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(**launch_kwargs)
            context = None
            try:
                context = browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0.0.0 Safari/537.36"
                    ),
                    locale="zh-CN",
                )
                if cookies:
                    _add_cookies(context, cookies)
                page = context.new_page()
                if media_collector is not None:
                    page.on("response", media_collector.on_response)
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                # 等反爬 JS 跑完，再展开描述并滚动评论区触发懒加载。
                _wait_for_page_ready(page)
                if media_collector is not None:
                    # 视频不播就不会有媒体请求，必须在取文本前后动一次播放。
                    _start_playback(page, media_collector, media_wait_ms)
                _expand_description(page)
                _scroll_comments(page)

                # 优先：渲染后的完整 HTML 交给既有解析器（复用内嵌 JSON 逻辑）
                try:
                    html = page.content()
                except Exception as exc:
                    logger.warning("读取页面 HTML 失败，尝试仅使用运行时状态：%s", exc)
                    html = ""
                result = parse_metadata_from_html(html, aweme_id)

                # HTML 里的 JS 可能含 undefined 等非 JSON 字面量；直接读取运行时对象。
                state = _initial_state_value(page)
                state_result = (
                    _metadata_from_state(state, aweme_id) if state is not None else None
                )
                if state_result:
                    if isinstance(result, dict) and result.get("ok"):
                        for field in (
                            "title",
                            "author",
                            "desc",
                            "tags",
                            "create_time",
                            "digg_count",
                            "comment_count",
                            "collect_count",
                            "share_count",
                        ):
                            current = result.get(field)
                            candidate = state_result.get(field)
                            if candidate and (
                                not current
                                or current in {"未知作者", "作者信息抓取失败"}
                            ):
                                result[field] = candidate
                        if state_result.get("video_url"):
                            result["video_url"] = state_result["video_url"]
                    else:
                        result = state_result

                if isinstance(result, dict) and result.get("ok"):
                    # 不再抓 video_url：大模型直接根据链接 + 页面文本总结，不需要视频流
                    documents: list[Any] = []
                    if state is not None:
                        documents.append(state)
                    try:
                        html_documents, _ = _json_documents(html)
                        documents.extend(html_documents)
                    except Exception as exc:
                        logger.warning("解析页面 HTML 内嵌 JSON 失败：%s", exc)
                    subtitles, comments = _sections_from_documents(
                        documents, result, aweme_id
                    )
                    dom_subtitles, dom_comments = _dom_page_sections(page, result)
                    for subtitle in dom_subtitles:
                        if subtitle not in subtitles:
                            subtitles.append(subtitle)
                    for comment in dom_comments:
                        if comment not in comments:
                            comments.append(comment)
                    subtitles = subtitles[:_MAX_SECTION_ITEMS]
                    comments = comments[:_MAX_SECTION_ITEMS]
                    result["subtitles"] = subtitles
                    result["comments"] = comments
                    result["page_text"] = _format_page_text(
                        result, subtitles, comments
                    )
                    return result

                # 兜底：从 DOM 取 <title> 与作者（稳定 selector）
                title = ""
                author = ""
                try:
                    title = page.title() or ""
                except Exception as exc:
                    logger.warning("读取页面标题失败：%s", exc)
                    title = ""
                m = re.search(r"^(.+?)(?:- 抖音|_抖音| \| 抖音)", title)
                if m:
                    title = m.group(1).strip()
                # 作者常在 meta[name=author] 或视频旁昵称。
                # 抖音视频页绝大多数没有这个 meta，用默认 30s 超时等于白等半分钟，这里压到 1.5s。
                try:
                    author = (
                        page.locator('meta[name="author"]').get_attribute(
                            "content", timeout=_AUTHOR_LOOKUP_TIMEOUT_MS
                        )
                        or ""
                    )
                except Exception as exc:
                    logger.warning("读取页面作者失败：%s", exc)
                    author = ""

                if title:
                    fallback = {
                        "ok": True,
                        "title": title,
                        "author": author or "未知作者",
                        "source_url": url,
                        "aweme_id": aweme_id,
                    }
                    subtitles, comments = _dom_page_sections(page, fallback)
                    fallback["subtitles"] = subtitles
                    fallback["comments"] = comments
                    fallback["page_text"] = _format_page_text(
                        fallback, subtitles, comments
                    )
                    return fallback
                return error_result(METADATA_NOT_FOUND, "浏览器渲染后仍未取到标题/作者")
            finally:
                if context is not None:
                    try:
                        context.close()
                    except Exception as exc:
                        logger.warning("关闭浏览器上下文失败：%s", exc)
                try:
                    browser.close()
                except Exception as exc:
                    logger.warning("关闭浏览器失败：%s", exc)
    except Exception as exc:  # 最后兜底：绝不抛栈
        logger.error("真机抓取失败：%s", exc)
        return error_result(BROWSER_ERROR, f"真机抓取失败：{exc}")


def fetch_page_text_via_browser(
    aweme_id: str,
    *,
    headless: bool = True,
    timeout_ms: int = 30000,
) -> dict[str, Any]:
    """Open the rendered page and return its title, description, captions and comments."""

    try:
        result = fetch_metadata_via_browser(
            aweme_id, headless=headless, timeout_ms=timeout_ms
        )
        if not isinstance(result, dict) or not result.get("ok"):
            return result if isinstance(result, dict) else error_result(
                BROWSER_ERROR, "真机页面抓取未返回有效结果"
            )
        page_text = result.get("page_text")
        if not isinstance(page_text, str) or not page_text.strip():
            logger.warning("浏览器渲染后仍未取到页面文本（aweme_id=%s）", aweme_id)
            return error_result(PAGE_TEXT_NOT_FOUND, "浏览器渲染后仍未取到页面文本")
        return {
            "ok": True,
            "aweme_id": aweme_id,
            "source_url": result.get("source_url"),
            "page_text": page_text.strip(),
            "subtitles": result.get("subtitles", []),
            "comments": result.get("comments", []),
        }
    except Exception as exc:
        logger.error("抓取页面文本失败：%s", exc)
        return error_result(BROWSER_ERROR, f"抓取页面文本失败：{exc}")
