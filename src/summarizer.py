"""Summarize a transcript or a video URL through an OpenAI-compatible chat API."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from .errors import SUMMARY_ERROR, error_result


_DEFAULT_MODEL = "gpt-4o-mini"
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•·]+|\d+[.)、])\s*")
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_SYSTEM_PROMPT_TRANSCRIPT = (
    "你是视频学习笔记助手。请把用户提供的 ASR 转写总结为 5 到 8 条核心要点。"
    "每条应是一句具体、可独立理解的中文陈述，保留关键概念、论据、步骤或结论，"
    "删去口头禅和重复内容，不编造转写中没有的信息。"
    "只输出 JSON 字符串数组，不要 Markdown、编号或额外说明。"
)
_SYSTEM_PROMPT_VIDEO = (
    "你是视频学习笔记助手。请综合用户提供的抖音视频链接、视频文字稿和页面文本，"
    "总结视频的 5 到 8 条核心要点。视频文字稿说明视频实际讲了什么，是知识内容的主要依据；"
    "页面文本（标题、描述、字幕、评论）说明页面信息和用户反响。"
    "每条应是一句具体、可独立理解的中文陈述，保留关键概念、论据、步骤或结论，"
    "删去口头禅和重复内容，不编造材料中没有的信息。"
    "只输出 JSON 字符串数组，不要 Markdown、编号或额外说明。"
)


def _create_client(api_key: str, base_url: str | None, timeout: float | None) -> Any:
    from openai import OpenAI

    kwargs: dict[str, Any] = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = base_url
    if timeout is not None:
        kwargs["timeout"] = timeout
    return OpenAI(**kwargs)


def _message_content(response: Any) -> str | None:
    choices = getattr(response, "choices", None)
    if not choices:
        return None
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                text = getattr(item, "text", None)
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return None


def _decode_json_array(content: str) -> list[Any] | None:
    start = content.find("[")
    end = content.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(content[start : end + 1])
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, list) else None


def _clean_point(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("point") or value.get("text") or value.get("content")
    if not isinstance(value, str):
        return ""
    point = re.sub(r"\s+", " ", value).strip()
    point = _LIST_PREFIX_RE.sub("", point).strip()
    return point


def parse_summary_points(content: str) -> list[str] | None:
    """Parse a model response into 5-8 unique points, or return ``None``."""

    if not isinstance(content, str):
        return None
    stripped = _FENCE_RE.sub("", content.strip()).strip()
    candidates = _decode_json_array(stripped)
    if candidates is None:
        candidates = [line for line in stripped.splitlines() if line.strip()]

    points: list[str] = []
    for candidate in candidates:
        point = _clean_point(candidate)
        if point and point not in points:
            points.append(point)
    if len(points) < 5:
        return None
    return points[:8]


def summarize_text(
    transcript: str,
    *,
    client: Any = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: float | None = 60.0,
) -> list[str] | dict[str, Any]:
    """Return 5-8 core points or a structured error for a transcript."""

    try:
        if not isinstance(transcript, str) or not transcript.strip():
            return error_result(SUMMARY_ERROR, "转写文字为空，无法生成 AI 总结")

        resolved_model = (
            model
            if isinstance(model, str) and model.strip()
            else os.environ.get("OPENAI_MODEL", _DEFAULT_MODEL) or _DEFAULT_MODEL
        ).strip()
        resolved_key = (
            api_key if isinstance(api_key, str) and api_key.strip() else os.environ.get("OPENAI_API_KEY", "")
        ).strip()
        resolved_base = (
            base_url
            if isinstance(base_url, str) and base_url.strip()
            else os.environ.get("OPENAI_BASE_URL", "")
        ).strip() or None

        active_client = client
        if active_client is None:
            if not resolved_key:
                return error_result(SUMMARY_ERROR, "未配置 OPENAI_API_KEY，无法生成 AI 总结")
            try:
                active_client = _create_client(resolved_key, resolved_base, timeout)
            except ImportError:
                return error_result(SUMMARY_ERROR, "未安装 openai，无法生成 AI 总结")
            except Exception as exc:
                return error_result(SUMMARY_ERROR, f"初始化大模型客户端失败：{exc}")

        try:
            response = active_client.chat.completions.create(
                model=resolved_model,
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT_TRANSCRIPT},
                    {"role": "user", "content": f"ASR 转写如下：\n{transcript.strip()}"},
                ],
                temperature=0.2,
            )
        except Exception as exc:
            return error_result(SUMMARY_ERROR, f"大模型 API 调用失败：{exc}")

        content = _message_content(response)
        points = parse_summary_points(content or "")
        if points is None:
            return error_result(SUMMARY_ERROR, "大模型未返回 5-8 条有效核心要点")
        return points
    except Exception as exc:
        return error_result(SUMMARY_ERROR, f"生成 AI 总结时发生未知错误：{exc}")


def summarize_video_url(
    video_url: str,
    page_text: str = "",
    transcript: str = "",
    *,
    client: Any = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: float | None = 60.0,
) -> list[str] | dict[str, Any]:
    """把抖音链接、视频文字稿和页面文本交给大模型综合总结。

    DeepSeek chat API 本身不能联网打开网页，因此文字稿由独立提取脚本生成，
    页面文本（标题、描述、字幕、评论）由调用方用 Playwright 抓取后传入。
    """

    try:
        if not isinstance(video_url, str) or not video_url.strip():
            return error_result(SUMMARY_ERROR, "视频链接为空，无法生成 AI 总结")

        resolved_model = (
            model
            if isinstance(model, str) and model.strip()
            else os.environ.get("OPENAI_MODEL", _DEFAULT_MODEL) or _DEFAULT_MODEL
        ).strip()
        resolved_key = (
            api_key if isinstance(api_key, str) and api_key.strip() else os.environ.get("OPENAI_API_KEY", "")
        ).strip()
        resolved_base = (
            base_url
            if isinstance(base_url, str) and base_url.strip()
            else os.environ.get("OPENAI_BASE_URL", "")
        ).strip() or None

        active_client = client
        if active_client is None:
            if not resolved_key:
                return error_result(SUMMARY_ERROR, "未配置 OPENAI_API_KEY，无法生成 AI 总结")
            try:
                active_client = _create_client(resolved_key, resolved_base, timeout)
            except ImportError:
                return error_result(SUMMARY_ERROR, "未安装 openai，无法生成 AI 总结")
            except Exception as exc:
                return error_result(SUMMARY_ERROR, f"初始化大模型客户端失败：{exc}")

        clean_transcript = transcript.strip() if isinstance(transcript, str) else ""
        clean_page_text = page_text.strip() if isinstance(page_text, str) else ""
        user_content = (
            f"抖音视频链接：{video_url.strip()}\n\n"
            f"视频文字稿：\n{clean_transcript or '（无视频文字稿）'}\n\n"
            f"页面文本：\n{clean_page_text or '（无页面文本）'}"
        )
        try:
            response = active_client.chat.completions.create(
                model=resolved_model,
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT_VIDEO},
                    {"role": "user", "content": user_content},
                ],
                temperature=0.2,
            )
        except Exception as exc:
            return error_result(SUMMARY_ERROR, f"大模型 API 调用失败：{exc}")

        content = _message_content(response)
        points = parse_summary_points(content or "")
        if points is None:
            return error_result(SUMMARY_ERROR, "大模型未返回 5-8 条有效核心要点")
        return points
    except Exception as exc:
        return error_result(SUMMARY_ERROR, f"生成 AI 总结时发生未知错误：{exc}")


def summarize_transcript(
    transcript: str,
    **kwargs: Any,
) -> list[str] | dict[str, Any]:
    """Explicit alias used by the note-generation pipeline."""

    return summarize_text(transcript, **kwargs)


def summarize(transcript: str, **kwargs: Any) -> list[str] | dict[str, Any]:
    """Short alias for callers that name the operation by its action."""

    return summarize_text(transcript, **kwargs)


__all__ = [
    "parse_summary_points",
    "summarize",
    "summarize_text",
    "summarize_transcript",
    "summarize_video_url",
]
