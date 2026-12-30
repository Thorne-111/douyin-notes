"""Extract a Douyin aweme ID and build its canonical video URL."""

from __future__ import annotations

import html
import re
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from .errors import (
    INVALID_AWEME_ID,
    INVALID_INPUT,
    INVALID_URL,
    NETWORK_ERROR,
    NETWORK_TIMEOUT,
    RESOLVE_ERROR,
    error_result,
)
from .http_client import requests


_ID_PATTERN = r"[0-9]+"
_FREE_TEXT_ID_PATTERN = r"[0-9]{15,20}"
_ID_RE = re.compile(rf"^{_ID_PATTERN}$")
_STANDARD_PATH_RE = re.compile(
    rf"^/(?:video|note|share/video|share/note)/({_ID_PATTERN})(?:/|$)", re.IGNORECASE
)
_SHORT_PATH_RE = re.compile(r"^/([A-Za-z0-9_-]+)/?$")
_URL_RE = re.compile(
    r"(?<![A-Za-z0-9.-])(?:https?://)?(?:[A-Za-z0-9-]+\.)*"
    r"(?:douyin\.com|iesdouyin\.com)/[^\s<>\"']+",
    re.IGNORECASE,
)
_LABELLED_ID_RE = re.compile(
    rf"(?:作品\s*ID|作品|视频\s*ID|aweme[ _-]?id)\s*[：:=]?\s*({_ID_PATTERN})",
    re.IGNORECASE,
)
_BARE_ID_RE = re.compile(rf"^\s*({_ID_PATTERN})\s*$")
_FREE_TEXT_ID_RE = re.compile(
    rf"(?<![0-9])({_FREE_TEXT_ID_PATTERN})(?![0-9])"
)
_QUERY_ID_KEYS = ("aweme_id", "item_id", "modal_id")

_STANDARD_HOSTS = {
    "douyin.com",
    "www.douyin.com",
    "m.douyin.com",
    "iesdouyin.com",
    "www.iesdouyin.com",
}
_SHORT_HOST = "v.douyin.com"
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


ShortLinkResolver = Callable[[str], Any]


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID_RE.fullmatch(value.strip()))


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _clean_candidate_url(value: str) -> str:
    cleaned = html.unescape(value).replace("\\/", "/").strip()
    cleaned = cleaned.rstrip("，。；！？、,.:;!?）)]}>")
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        return f"https://{cleaned}"
    return cleaned


def _id_from_url(value: str) -> str | None:
    """Return an ID only from a known Douyin URL field, never page prose."""

    url = _clean_candidate_url(value)
    host = _host(url)
    if host not in _STANDARD_HOSTS and host != _SHORT_HOST:
        return None

    parsed = urlsplit(url)
    path_match = _STANDARD_PATH_RE.match(parsed.path)
    if path_match:
        return path_match.group(1)

    query = parse_qs(parsed.query)
    for key in _QUERY_ID_KEYS:
        for candidate in query.get(key, []):
            if _ID_RE.fullmatch(candidate):
                return candidate
    return None


def _direct_short_id(url: str) -> str | None:
    parsed = urlsplit(_clean_candidate_url(url))
    if _host(url) != _SHORT_HOST:
        return None
    match = _SHORT_PATH_RE.match(parsed.path)
    if match and _ID_RE.fullmatch(match.group(1)):
        return match.group(1)
    return None


def _urls_in_text(text: str) -> list[str]:
    return [_clean_candidate_url(match.group(0)) for match in _URL_RE.finditer(text)]


def _default_resolve_short_url(
    short_url: str, *, timeout: float = 10.0, session: Any = None
) -> dict[str, str]:
    requester = session if session is not None else requests
    try:
        response = requester.get(
            short_url,
            headers=_BROWSER_HEADERS,
            timeout=timeout,
            allow_redirects=True,
        )
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
        return {
            "url": str(getattr(response, "url", "") or ""),
            "text": str(getattr(response, "text", "") or ""),
        }
    except requests.Timeout as exc:
        raise _ResolutionError(NETWORK_TIMEOUT, "解析短链超时") from exc
    except requests.RequestException as exc:
        raise _ResolutionError(NETWORK_ERROR, "解析短链时网络请求失败") from exc


class _ResolutionError(Exception):
    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message


def _id_from_resolved_value(resolved: Any, aweme_id: str | None) -> str | None:
    if isinstance(resolved, str):
        cleaned = resolved.strip()
        if cleaned.lower().startswith(("http://", "https://")):
            return _id_from_url(cleaned)
        # A resolver may return HTML. Prefer the canonical link or explicit ID field.
        match = re.search(rf'(?i)["\']aweme[_-]?id["\']\s*:\s*["\']?({_ID_PATTERN})', cleaned)
        if match:
            return match.group(1)
        canonical = re.search(
            r'<link\b(?=[^>]*\brel=["\']canonical["\'])[^>]*\bhref=["\']([^"\']+)',
            cleaned,
            re.IGNORECASE,
        )
        return _id_from_url(canonical.group(1)) if canonical else None

    if isinstance(resolved, dict):
        for key in ("url", "final_url", "source_url"):
            value = resolved.get(key)
            if isinstance(value, str):
                found = _id_from_url(value)
                if found:
                    return found
        for key in ("text", "html", "content"):
            value = resolved.get(key)
            if isinstance(value, str):
                found = _id_from_resolved_value(value, aweme_id)
                if found:
                    return found
        return None

    final_url = getattr(resolved, "url", None)
    if isinstance(final_url, str):
        found = _id_from_url(final_url)
        if found:
            return found
    body = getattr(resolved, "text", None)
    if isinstance(body, str):
        return _id_from_resolved_value(body, aweme_id)
    return None


def extract_aweme_id(
    text: str,
    resolver: ShortLinkResolver | None = None,
    session: Any = None,
    timeout: float = 10.0,
) -> str | dict[str, Any]:
    """Extract the numeric aweme ID from share text, links, or a bare ID.

    A real alphanumeric ``v.douyin.com`` short link needs its redirect target.
    Tests and callers can supply ``resolver`` to avoid network access. Invalid
    input returns the shared structured error object instead of raising.
    """

    try:
        if not isinstance(text, str) or not text.strip():
            return error_result(INVALID_INPUT, "分享文本不能为空")

        normalized_text = html.unescape(text).replace("\\/", "/")

        # Standard URLs are authoritative and should win over unrelated links.
        for url in _urls_in_text(normalized_text):
            found = _id_from_url(url)
            if found:
                return found

        for url in _urls_in_text(normalized_text):
            if _host(url) != _SHORT_HOST:
                continue
            found = _direct_short_id(url)
            if found:
                return found

            parsed = urlsplit(url)
            match = _SHORT_PATH_RE.match(parsed.path)
            if not match:
                continue
            short_url = f"https://{_SHORT_HOST}/{match.group(1)}/"
            try:
                if resolver is None:
                    resolved = _default_resolve_short_url(
                        short_url, timeout=timeout, session=session
                    )
                else:
                    resolved = resolver(short_url)
            except _ResolutionError as exc:
                return error_result(exc.error_type, exc.message)
            except requests.Timeout:
                return error_result(NETWORK_TIMEOUT, "解析短链超时")
            except requests.RequestException:
                return error_result(NETWORK_ERROR, "解析短链时网络请求失败")
            except Exception:
                return error_result(RESOLVE_ERROR, "短链解析器执行失败")

            found = _id_from_resolved_value(resolved, None)
            if found:
                return found
            return error_result(INVALID_URL, "短链未指向可识别的抖音作品")

        labelled = _LABELLED_ID_RE.search(normalized_text)
        if labelled:
            return labelled.group(1)

        bare = _BARE_ID_RE.fullmatch(normalized_text)
        if bare:
            return bare.group(1)

        free_text = _FREE_TEXT_ID_RE.search(normalized_text)
        if free_text:
            return free_text.group(1)

        return error_result(INVALID_URL, "未找到抖音作品链接或作品 ID")
    except Exception:
        return error_result(INVALID_URL, "解析分享文本时发生未知错误")


def extract_author_from_share_text(text: str) -> str | None:
    """从分享文本【xxx的作品】里提取作者名；提取不到返回 None。

    抖音分享文案常带「看看【某某的作品】」，这是未登录态下最稳的作者来源。
    """

    if not isinstance(text, str) or not text.strip():
        return None
    m = re.search(r"[【\[]([^】\]]{1,30}?)的作品[】\]]", text)
    if m:
        name = m.group(1).strip()
        return name or None
    return None


def normalize_url(
    text: str,
    resolver: ShortLinkResolver | None = None,
    session: Any = None,
    timeout: float = 10.0,
) -> str | dict[str, Any]:
    """Return ``https://www.douyin.com/video/<aweme_id>`` for share text."""

    try:
        result = extract_aweme_id(text, resolver=resolver, session=session, timeout=timeout)
        if not isinstance(result, str):
            return result
        if not _valid_id(result):
            return error_result(INVALID_AWEME_ID, "作品 ID 格式无效")
        return f"https://www.douyin.com/video/{result}"
    except Exception:
        return error_result(INVALID_URL, "规范化抖音链接时发生未知错误")
