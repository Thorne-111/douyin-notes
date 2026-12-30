"""Render fetched metadata as a structured Markdown learning note."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
import re
from typing import Any, Mapping

from .errors import INVALID_DATE, INVALID_METADATA, error_result
from .link_parser import normalize_url


_AWEME_ID_RE = re.compile(r"^[0-9]+$")
_ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_HASHTAG_RE = re.compile(r"#([^#\r\n]+?)#")
_SENTENCE_SPLIT_RE = re.compile(
    r"(?:\r?\n+|[。！？!?]+|(?<!\d)\.(?=\s|$))+"
)
_DOUYIN_TIMEZONE = timezone(timedelta(hours=8))
_UNKNOWN = "未知"
_AUTHOR_FETCH_FAILED = "作者信息抓取失败"
_UNKNOWN_AUTHORS = {"", "未知", "未知作者", "unknown"}
_TRANSCRIPT_LIMIT = 2000
_PAGE_TEXT_LIMIT = 8000
_POINT_PREFIX_RE = re.compile(r"^(?:[-*•·]+|\d+[.)、])\s*")
_REVIEW_GUIDANCE = (
    "笔记说明：核心要点由标题、视频描述和话题标签自动提炼，互动数据以抓取时页面展示为准；"
    "自动整理内容仅供复习参考，请结合原视频核对。复盘时可在“我的思考”中记录核心观点、"
    "关键论据、个人启发、待验证疑问与下一步行动，也可补充适用场景、不同意见及后续实践结果，"
    "方便日后检索、复习和更新。"
)
_V3_REVIEW_GUIDANCE = (
    "笔记说明：ASR 转写由本地 Whisper 生成，核心要点由大模型依据转写自动总结；"
    "自动整理内容可能因录音质量、口音、背景音乐或模型理解出现遗漏与误识别，仅供复习参考，"
    "请结合原视频画面与字幕核对。复盘时可在“我的思考”中记录个人启发、待验证疑问与下一步行动，"
    "也可补充核心概念、关键论据、适用场景、前提边界、不同意见及后续实践结果。"
    "建议优先记录能改变理解或行动的内容，并在实践后回看总结是否准确、是否仍需补充证据。"
)
_V31_REVIEW_GUIDANCE = (
    "笔记说明：页面文本（标题、描述、字幕与评论区）由浏览器抓取，核心要点由大模型依据页面文本自动总结；"
    "评论区和字幕可能受页面展示范围、登录状态及模型理解影响而出现遗漏或误读，仅供复习参考，"
    "请结合原视频画面与声音核对。复盘时可在“我的思考”中记录个人启发、待验证疑问与下一步行动，"
    "也可补充核心概念、关键论据、适用场景、前提边界、不同意见及后续实践结果。"
)
_V4_REVIEW_GUIDANCE = (
    "笔记说明：视频文字稿由本地 Whisper 识别，页面文本（标题、描述、字幕与评论区）由浏览器抓取，"
    "核心要点由大模型综合视频文字稿和页面文本自动总结。"
    "文字稿可能因录音质量、口音、背景音乐或模型理解出现遗漏与误识别；"
    "评论区和字幕也可能受页面展示范围、登录状态影响，仅供复习参考，请结合原视频画面与声音核对。"
    "复盘时可在“我的思考”中记录个人启发、待验证疑问与下一步行动，"
    "也可补充核心概念、关键论据、适用场景、前提边界、不同意见及后续实践结果。"
)


def _single_line(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _multiline(value: Any) -> str:
    """Trim only the outside of a description so its full text is retained."""

    return value.strip() if isinstance(value, str) else ""


def _render_date(value: date | datetime | str | None) -> str | dict[str, Any]:
    if value is None:
        return date.today().isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return error_result(INVALID_DATE, "收录日期必须为 YYYY-MM-DD")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return error_result(INVALID_DATE, "收录日期不是有效日期")


def _render_optional_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()

    timestamp: float
    if isinstance(value, str):
        candidate = value.strip()
        if not candidate:
            return _UNKNOWN
        if _ISO_DATE_RE.fullmatch(candidate):
            try:
                return date.fromisoformat(candidate).isoformat()
            except ValueError:
                return _UNKNOWN
        try:
            timestamp = float(candidate)
        except ValueError:
            return _UNKNOWN
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        timestamp = float(value)
    else:
        return _UNKNOWN

    if not math.isfinite(timestamp):
        return _UNKNOWN
    magnitude = abs(timestamp)
    if magnitude >= 1e14:
        timestamp /= 1_000_000
    elif magnitude >= 1e11:
        timestamp /= 1_000
    try:
        return datetime.fromtimestamp(timestamp, tz=_DOUYIN_TIMEZONE).date().isoformat()
    except (OSError, OverflowError, ValueError):
        return _UNKNOWN


def _render_count(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return _UNKNOWN
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if math.isfinite(value) and value.is_integer() else _UNKNOWN
    if isinstance(value, str):
        return _single_line(value) or _UNKNOWN
    return _UNKNOWN


def _render_author(value: Any) -> str:
    if not isinstance(value, str):
        return _AUTHOR_FETCH_FAILED
    author = _single_line(value)
    return _AUTHOR_FETCH_FAILED if author.casefold() in _UNKNOWN_AUTHORS else author


def _clean_tag(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    tag = re.sub(r"\s+", " ", value).strip(" \t#，。；、,.;:：!！?？")
    return tag


def _normalise_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        candidates = re.split(r"[\s,，]+", value.strip())
    elif isinstance(value, (list, tuple)):
        candidates = value
    else:
        candidates = []

    tags: list[str] = []
    for candidate in candidates:
        tag = _clean_tag(candidate)
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _collect_tags(metadata: Mapping[str, Any], description: str, title: str) -> list[str]:
    supplied = metadata.get("tags")
    if supplied in (None, "", []):
        supplied = metadata.get("hashtags")
    tags = _normalise_tags(supplied)

    for source in (description, title):
        for match in _HASHTAG_RE.finditer(source):
            tag = _clean_tag(match.group(1))
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def _core_points(description: str, title: str, tags: list[str]) -> list[str]:
    points: list[str] = []
    for sentence in _SENTENCE_SPLIT_RE.split(description):
        point = _single_line(sentence)
        point = re.sub(r"^(?:[-*•·]+|\d+[.)、])\s*", "", point).strip()
        if point and point not in points:
            points.append(point)
        if len(points) == 5:
            break

    tag_line = " ".join(f"#{tag}" for tag in tags)
    supplements = []
    if tag_line:
        supplements.append(f"涉及话题：{tag_line}。")
    supplements.extend(
        [
            f"主题：{title}。",
            "原视频未提供更多文字描述，建议结合视频内容补充要点。",
            "可结合原视频画面与讲解，继续补充关键信息。",
        ]
    )
    for supplement in supplements:
        if len(points) >= 3:
            break
        normalized = _single_line(supplement)
        if normalized not in points:
            points.append(normalized)
    return points[:5]


def _normalise_transcript(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    transcript = value.strip()
    return transcript[:_TRANSCRIPT_LIMIT] if transcript else None


def _normalise_page_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    page_text = value.strip()
    return page_text[:_PAGE_TEXT_LIMIT] if page_text else None


def _normalise_summary_points(value: Any) -> list[str] | None:
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, (list, tuple)):
        return None

    points: list[str] = []
    for candidate in value:
        if not isinstance(candidate, str):
            return None
        point = _single_line(candidate)
        point = _POINT_PREFIX_RE.sub("", point).strip()
        if not point:
            return None
        if point not in points:
            points.append(point)
    if len(points) < 5:
        return None
    return points[:8]


def render_note(
    metadata: Mapping[str, Any],
    collected_date: date | datetime | str | None = None,
    *,
    transcript: Any = None,
    summary_points: Any = None,
    page_text: Any = None,
) -> str | dict[str, Any]:
    """文字材料和 AI 要点可用时生成增强笔记，否则降级为 v2.0。

    页面文本与视频文字稿同时可用时生成 v4.0；仅有一种材料时沿用 v3.x。
    任一增强材料或 AI 要点不可用时统一降级为 v2.0，避免输出半成品结构。
    """

    try:
        if not isinstance(metadata, Mapping):
            return error_result(INVALID_METADATA, "元数据必须是结构化对象")
        if metadata.get("ok") is False:
            return error_result(
                str(metadata.get("error_type") or INVALID_METADATA),
                str(metadata.get("message") or "上游元数据抓取失败"),
            )

        aweme_id = metadata.get("aweme_id")
        if not isinstance(aweme_id, str) or not _AWEME_ID_RE.fullmatch(aweme_id):
            return error_result(INVALID_METADATA, "元数据缺少有效的作品 ID")

        title = _single_line(metadata.get("title", ""))
        author = _render_author(metadata.get("author"))
        if not title:
            return error_result(INVALID_METADATA, "元数据缺少标题")

        source_url = normalize_url(aweme_id)
        if not isinstance(source_url, str):
            return source_url

        rendered_date = _render_date(collected_date)
        if not isinstance(rendered_date, str):
            return rendered_date

        description = _multiline(metadata.get("desc"))
        tags = _collect_tags(metadata, description, title)
        tag_line = " ".join(f"#{tag}" for tag in tags) or "[]"
        points = _core_points(description, title, tags)
        point_lines = "".join(f"{index}. {point}\n" for index, point in enumerate(points, 1))
        published_date = _render_optional_date(metadata.get("create_time"))
        prefix = (
            f"# {title}\n\n"
            "## 元数据\n"
            f"- 作者：{author}\n"
            f"- 原链接：{source_url}\n"
            f"- 作品ID：{aweme_id}\n"
            f"- 发布日期：{published_date}\n"
            f"- 收录日期：{rendered_date}\n\n"
            "## 互动数据\n"
            f"- 点赞：{_render_count(metadata.get('digg_count'))}\n"
            f"- 评论：{_render_count(metadata.get('comment_count'))}\n"
            f"- 收藏：{_render_count(metadata.get('collect_count'))}\n"
            f"- 分享：{_render_count(metadata.get('share_count'))}\n\n"
            "## 话题标签\n"
            f"{tag_line}\n\n"
            "## 视频描述\n"
            f"{description or '（无描述）'}\n\n"
        )

        clean_page_text = _normalise_page_text(page_text)
        clean_transcript = _normalise_transcript(transcript)
        ai_points = _normalise_summary_points(summary_points)
        if clean_page_text is not None and ai_points is not None:
            ai_lines = "".join(
                f"{index}. {point}\n" for index, point in enumerate(ai_points, 1)
            )
            transcript_block = ""
            review_guidance = _V31_REVIEW_GUIDANCE
            if clean_transcript is not None:
                transcript_block = (
                    "## 视频文字稿\n"
                    + f"{clean_transcript}\n\n"
                )
                review_guidance = _V4_REVIEW_GUIDANCE
            return (
                prefix
                + "## 页面文本\n"
                + f"{clean_page_text}\n\n"
                + transcript_block
                + "## AI 总结的核心要点\n"
                + f"{ai_lines}\n"
                + "## 我的思考\n\n"
                + "（待人工补充）\n\n"
                + f"{review_guidance}\n"
            )
        if clean_transcript is not None and ai_points is not None:
            ai_lines = "".join(
                f"{index}. {point}\n" for index, point in enumerate(ai_points, 1)
            )
            return (
                prefix
                + "## 视频文字稿\n"
                + f"{clean_transcript}\n\n"
                + "## AI 总结的核心要点\n"
                + f"{ai_lines}\n"
                + "## 我的思考\n\n"
                + "（待人工补充）\n\n"
                + f"{_V3_REVIEW_GUIDANCE}\n"
            )

        return (
            prefix
            + "## 核心要点\n\n"
            + f"{point_lines}\n"
            + "## 我的思考\n\n"
            + "（待人工补充）\n\n"
            + f"{_REVIEW_GUIDANCE}\n"
        )
    except Exception:
        return error_result(INVALID_METADATA, "渲染笔记时发生未知错误")


def render_markdown(
    metadata: Mapping[str, Any],
    collected_date: date | datetime | str | None = None,
    *,
    transcript: Any = None,
    summary_points: Any = None,
    page_text: Any = None,
) -> str | dict[str, Any]:
    """Compatibility alias for callers that describe the operation as rendering."""

    return render_note(
        metadata,
        collected_date,
        transcript=transcript,
        summary_points=summary_points,
        page_text=page_text,
    )
