"""Fetch and parse Douyin metadata from a page's embedded JSON."""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Mapping
from urllib.parse import unquote

from .errors import (
    BROWSER_ERROR,
    HTTP_ERROR,
    INVALID_AWEME_ID,
    METADATA_NOT_FOUND,
    NETWORK_ERROR,
    NETWORK_TIMEOUT,
    PARSE_ERROR,
    error_result,
)
from .http_client import requests


logger = logging.getLogger(__name__)
_AWEME_ID_RE = re.compile(r"^[0-9]+$")
_ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_HASHTAG_RE = re.compile(r"#([^#\r\n]+?)#")
_COUNT_FIELDS = ("digg_count", "comment_count", "collect_count", "share_count")
_AUTHOR_FETCH_FAILED = "作者信息抓取失败"
_DOUYIN_TIMEZONE = timezone(timedelta(hours=8))
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}
_JSON_SCRIPT_IDS = {
    "render_data",
    "__universal_data_for_rehydration__",
    "__initial_state__",
    "router_data",
}
_ASSIGNMENT_RE = re.compile(
    r"(?:window\.)?(?:__INITIAL_STATE__|_ROUTER_DATA|RENDER_DATA)\s*=\s*",
    re.IGNORECASE,
)


def _aweme_url(aweme_id: str) -> str:
    return f"https://www.douyin.com/video/{aweme_id}"


def _fetch_metadata_with_browser(aweme_id: str) -> dict[str, Any]:
    """Reuse the Playwright fetcher without allowing failures to escape."""

    try:
        # Imported lazily because browser_fetcher reuses this module's HTML parser.
        from .browser_fetcher import fetch_metadata_via_browser

        result = fetch_metadata_via_browser(aweme_id)
    except Exception as exc:
        logger.warning("Playwright 真机抓取异常，继续尝试降级：%s", exc)
        return error_result(BROWSER_ERROR, f"真机抓取失败：{exc}")
    if not isinstance(result, dict):
        return error_result(BROWSER_ERROR, "真机抓取未返回有效结果")
    return result


class _ScriptCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[tuple[dict[str, str], str]] = []
        self._attrs: dict[str, str] | None = None
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self._attrs = {
                key.lower(): (value or "") for key, value in attrs
            }
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._attrs is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._attrs is not None:
            self.scripts.append((self._attrs, "".join(self._parts)))
            self._attrs = None
            self._parts = []


def _decode_json_document(raw: str) -> Any:
    candidate = raw.strip().lstrip("\ufeff")
    if not candidate:
        raise ValueError("empty script")

    for value in (candidate, unquote(candidate)):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass

    assignment = _ASSIGNMENT_RE.search(candidate)
    source = candidate[assignment.end() :].lstrip() if assignment else candidate
    decoder = json.JSONDecoder()
    try:
        document, _ = decoder.raw_decode(source)
        return document
    except json.JSONDecodeError as exc:
        raise ValueError("script does not contain valid JSON") from exc


def _json_documents(page_html: str) -> tuple[list[Any], bool]:
    collector = _ScriptCollector()
    collector.feed(page_html)
    collector.close()

    documents: list[Any] = []
    saw_json_candidate = False
    for attrs, raw in collector.scripts:
        script_id = attrs.get("id", "").strip().lower()
        script_type = attrs.get("type", "").strip().lower()
        is_candidate = (
            script_id in _JSON_SCRIPT_IDS
            or script_type in {"application/json", "application/ld+json"}
            or bool(_ASSIGNMENT_RE.search(raw))
            or raw.lstrip().startswith(("%7B", "%5B"))
        )
        if not is_candidate:
            continue
        saw_json_candidate = True
        try:
            documents.append(_decode_json_document(raw))
        except (ValueError, TypeError):
            continue
    return documents, saw_json_candidate


def _as_id(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if isinstance(value, str) and _AWEME_ID_RE.fullmatch(value.strip()):
        return value.strip()
    return None


def _format_create_time(value: Any) -> str:
    """Convert a Unix timestamp to a Douyin-local YYYY-MM-DD date."""

    if isinstance(value, str):
        candidate = value.strip()
        if _ISO_DATE_RE.fullmatch(candidate):
            try:
                return date.fromisoformat(candidate).isoformat()
            except ValueError:
                return ""
        try:
            timestamp = float(candidate)
        except ValueError:
            return ""
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        timestamp = float(value)
    else:
        return ""

    if not math.isfinite(timestamp):
        return ""
    # Douyin occasionally exposes microsecond or millisecond timestamps.
    magnitude = abs(timestamp)
    if magnitude >= 1e14:
        timestamp /= 1_000_000
    elif magnitude >= 1e11:
        timestamp /= 1_000
    try:
        return datetime.fromtimestamp(timestamp, tz=_DOUYIN_TIMEZONE).date().isoformat()
    except (OSError, OverflowError, ValueError):
        return ""


def _extract_count(node: dict[str, Any], field: str) -> str:
    statistics = node.get("statistics") or node.get("stats") or node.get("statistic")
    containers = [node]
    if isinstance(statistics, dict):
        containers.append(statistics)
    for container in containers:
        if field not in container:
            continue
        value = container.get(field)
        if isinstance(value, bool) or value is None:
            return ""
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            return str(int(value)) if math.isfinite(value) and value.is_integer() else ""
        if isinstance(value, str):
            return value.strip()
        return ""
    return ""


def _extract_hashtags(*values: Any) -> str:
    tags: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        for match in _HASHTAG_RE.finditer(value):
            tag = re.sub(r"\s+", " ", match.group(1)).strip(" \t，。；、,.;:：!！?？")
            if tag and tag not in tags:
                tags.append(tag)
    return " ".join(f"#{tag}" for tag in tags)


def _playable_url(value: Any) -> str:
    """Return the first HTTP(S) URL from a Douyin play/download address."""

    if isinstance(value, str):
        candidate = value.strip()
        return candidate if candidate.startswith(("http://", "https://")) else ""
    if isinstance(value, Mapping):
        for key in ("url_list", "urlList", "url", "src"):
            if key in value:
                found = _playable_url(value[key])
                if found:
                    return found
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _playable_url(item)
            if found:
                return found
    return ""


def _extract_video_url(node: dict[str, Any]) -> str:
    video = node.get("video")
    if not isinstance(video, Mapping):
        return ""

    for key in ("play_addr", "playAddr", "play_addr_h264", "download_addr", "downloadAddr"):
        found = _playable_url(video.get(key))
        if found:
            return found

    bit_rates = video.get("bit_rate") or video.get("bitRate") or []
    if isinstance(bit_rates, list):
        for item in bit_rates:
            if isinstance(item, Mapping):
                found = _playable_url(item.get("play_addr") or item.get("playAddr"))
                if found:
                    return found
    return _playable_url(video.get("url") or video.get("src"))


def _candidate_metadata(node: dict[str, Any], aweme_id: str) -> dict[str, str] | None:
    object_id = _as_id(node.get("aweme_id") or node.get("awemeId") or node.get("id"))
    if object_id != aweme_id:
        return None

    title = node.get("title") or node.get("caption") or node.get("desc")
    if not isinstance(title, str) or not title.strip():
        return None

    author_value = node.get("author") or node.get("author_info") or node.get("authorInfo")
    author: Any = None
    if isinstance(author_value, dict):
        author = (
            author_value.get("nickname")
            or author_value.get("name")
            or author_value.get("unique_id")
        )
    elif isinstance(author_value, str):
        author = author_value
    author = author or node.get("author_name") or node.get("nickname")
    if not isinstance(author, str) or not author.strip():
        author = _AUTHOR_FETCH_FAILED

    raw_desc = node.get("desc")
    desc = raw_desc.strip() if isinstance(raw_desc, str) else ""
    create_time = node.get("create_time")
    if create_time is None:
        create_time = node.get("createTime")

    metadata = {
        "title": title.strip(),
        "author": author.strip(),
        "create_time": _format_create_time(create_time),
        "desc": desc,
        "tags": _extract_hashtags(desc, title),
        "video_url": _extract_video_url(node),
    }
    for field in _COUNT_FIELDS:
        metadata[field] = _extract_count(node, field)
    return metadata


def _find_metadata(document: Any, aweme_id: str) -> dict[str, str] | None:
    """Depth-first search limited to JSON objects with an exact target ID."""

    stack = [document]
    visited = 0
    best: dict[str, str] | None = None
    best_score = -1
    while stack:
        current = stack.pop()
        visited += 1
        if visited > 100_000:
            break
        if isinstance(current, dict):
            found = _candidate_metadata(current, aweme_id)
            if found:
                score = int(found["author"] != _AUTHOR_FETCH_FAILED) + int(
                    bool(found.get("video_url"))
                )
                if score > best_score:
                    best = found
                    best_score = score
                if score == 2:
                    return found
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))
    return best


def parse_metadata_from_html(page_html: str, aweme_id: str) -> dict[str, Any]:
    """Parse metadata from embedded JSON without making a network request."""

    try:
        if not isinstance(aweme_id, str) or not _AWEME_ID_RE.fullmatch(aweme_id):
            return error_result(INVALID_AWEME_ID, "作品 ID 必须是非空数字串")
        if not isinstance(page_html, str) or not page_html.strip():
            return error_result(PARSE_ERROR, "页面内容为空，无法读取内嵌 JSON")

        documents, saw_json_candidate = _json_documents(page_html)
        for document in documents:
            metadata = _find_metadata(document, aweme_id)
            if metadata:
                return {
                    "ok": True,
                    "title": metadata["title"],
                    "author": metadata["author"],
                    "source_url": _aweme_url(aweme_id),
                    "aweme_id": aweme_id,
                    "create_time": metadata.get("create_time", ""),
                    "digg_count": metadata.get("digg_count", ""),
                    "comment_count": metadata.get("comment_count", ""),
                    "collect_count": metadata.get("collect_count", ""),
                    "share_count": metadata.get("share_count", ""),
                    "desc": metadata.get("desc", ""),
                    "tags": metadata.get("tags", ""),
                    "video_url": metadata.get("video_url", ""),
                }

        if saw_json_candidate and not documents:
            return error_result(PARSE_ERROR, "页面内嵌数据无法解析为 JSON")
        return error_result(METADATA_NOT_FOUND, "内嵌数据中未找到目标作品的标题")
    except Exception:
        return error_result(PARSE_ERROR, "解析页面内嵌数据时发生未知错误")


def fetch_aweme_metadata(
    aweme_id: str,
    session: Any = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Fetch metadata, using Playwright when the direct page has no video URL."""

    try:
        if not isinstance(aweme_id, str) or not _AWEME_ID_RE.fullmatch(aweme_id):
            return error_result(INVALID_AWEME_ID, "作品 ID 必须是非空数字串")

        requester = session if session is not None else requests
        request_result: dict[str, Any] | None = None
        request_error: dict[str, Any] | None = None
        try:
            response = requester.get(
                _aweme_url(aweme_id),
                headers=_BROWSER_HEADERS,
                timeout=timeout,
            )
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()

            page_html = getattr(response, "text", None)
            if not isinstance(page_html, str):
                content = getattr(response, "content", b"")
                if isinstance(content, bytes):
                    page_html = content.decode("utf-8", errors="replace")
                else:
                    page_html = ""
            request_result = parse_metadata_from_html(page_html, aweme_id)
        except requests.Timeout:
            request_error = error_result(NETWORK_TIMEOUT, "抓取作品页面超时")
        except requests.HTTPError:
            request_error = error_result(HTTP_ERROR, "作品页面返回异常 HTTP 状态")
        except requests.RequestException:
            request_error = error_result(NETWORK_ERROR, "抓取作品页面时网络请求失败")
        except Exception:
            request_error = error_result(NETWORK_ERROR, "抓取作品页面时发生未知网络错误")

        if request_error is not None:
            return request_error

        if request_result and request_result.get("ok"):
            request_video_url = _playable_url(request_result.get("video_url"))
            if request_video_url:
                request_result["video_url"] = request_video_url
                return request_result

        # Anti-bot responses can be valid HTML without metadata. Let a real
        # browser execute the page and expose __INITIAL_STATE__ or <video>.
        browser_result = _fetch_metadata_with_browser(aweme_id)
        browser_video_url = _playable_url(browser_result.get("video_url"))

        if request_result and request_result.get("ok"):
            return request_result

        if browser_result.get("ok"):
            return browser_result

        failure = request_result or request_error or error_result(PARSE_ERROR, "未能取得作品元数据")
        logger.warning(
            "普通抓取与 Playwright 真机抓取均失败：%s；%s",
            failure.get("message") or failure.get("error_type"),
            browser_result.get("message") or browser_result.get("error_type"),
        )
        return failure
    except Exception:
        return error_result(NETWORK_ERROR, "抓取作品元数据时发生未知错误")
