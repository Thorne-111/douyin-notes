"""抓流层：从浏览器网络响应里挑出音频流，并用 ffmpeg 只抽音频。

这一层的存在理由是抖音 2026 年起改成 blob + MSE 播放：DOM 里只有 ``blob:`` URL，
真实地址只能从网络层拦截。经验来自上游 ``extract_douyin.py`` 的本地补丁
（拦 media-audio、排除占位 uuu_ 段、ffmpeg 带 UA/Referer 只取音频轨）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import subprocess
import time
from typing import Any, Iterable, Sequence

logger = logging.getLogger(__name__)

MEDIA_CONTENT_MARKERS = ("video", "audio", "octet")
PLACEHOLDER_MARKERS = ("uuu_",)
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
DEFAULT_REFERER = "https://www.douyin.com/"

STRATEGY_AUDIO_TRACK = "media_audio"
STRATEGY_AUDIO_TYPE = "audio_content_type"
STRATEGY_VIDEO_TRACK = "media_video"
STRATEGY_FALLBACK = "fallback"
# ffmpeg 的 http 协议会把整块请求头读进定长缓冲，超过约 4KB 直接报 "overlong headers"。
_MAX_HEADER_BYTES = 3800


@dataclass(frozen=True)
class MediaHit:
    """一条被拦截到的媒体响应。"""

    url: str
    content_type: str = ""
    status: int = 0
    content_length: int = 0

    @property
    def is_placeholder(self) -> bool:
        return any(marker in self.url for marker in PLACEHOLDER_MARKERS)

    def probe(self, *, ok: bool, note: str = "") -> dict[str, Any]:
        return {
            "strategy": classify_url(self.url, self.content_type),
            "ok": ok,
            "http_status": self.status or None,
            "audio_bytes": self.content_length or None,
            "note": note,
        }


def is_media_response(content_type: str | None) -> bool:
    """Content-Type 里带 video/audio/octet 就记为候选媒体。"""

    if not isinstance(content_type, str):
        return False
    lowered = content_type.lower()
    return any(marker in lowered for marker in MEDIA_CONTENT_MARKERS)


def classify_url(url: str, content_type: str = "") -> str:
    """给音频流地址打标签，用于展示与探针记录。"""

    if "media-audio" in url:
        return STRATEGY_AUDIO_TRACK
    if "media-video" in url:
        return STRATEGY_VIDEO_TRACK
    if isinstance(content_type, str) and content_type.lower().startswith("audio/"):
        return STRATEGY_AUDIO_TYPE
    return STRATEGY_FALLBACK


class MediaCollector:
    """挂在 ``page.on("response")`` 上的收集器，鸭子类型即可，不依赖 playwright。"""

    def __init__(self) -> None:
        self.hits: list[MediaHit] = []
        self._seen: set[str] = set()

    def on_response(self, response: Any) -> None:
        try:
            headers = getattr(response, "headers", None) or {}
            if hasattr(headers, "get"):
                content_type = headers.get("content-type") or headers.get("Content-Type") or ""
            else:  # pragma: no cover - 兜底，playwright 给的是 dict
                content_type = ""
            if not is_media_response(content_type):
                return
            url = getattr(response, "url", "") or ""
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                return
            if url in self._seen:
                return
            self._seen.add(url)
            status = getattr(response, "status", 0)
            length = 0
            if hasattr(headers, "get"):
                raw_length = headers.get("content-length") or headers.get("Content-Length") or 0
                try:
                    length = int(raw_length)
                except (TypeError, ValueError):
                    length = 0
            self.hits.append(
                MediaHit(
                    url=url,
                    content_type=str(content_type),
                    status=int(status) if isinstance(status, int) else 0,
                    content_length=length,
                )
            )
            logger.debug("拦到媒体响应：%s (%s)", classify_url(url, str(content_type)), url[:80])
        except Exception as exc:  # 拦截失败不能拖垮整条链路
            logger.debug("记录媒体响应失败：%s", exc)

    @property
    def real_hits(self) -> list[MediaHit]:
        return [hit for hit in self.hits if not hit.is_placeholder]

    def has_audio(self) -> bool:
        url, _ = pick_audio_url(self.hits)
        return bool(url)

    def pick(self) -> tuple[str, str]:
        return pick_audio_url(self.hits)

    def summary(self) -> list[dict[str, Any]]:
        return [
            {
                "strategy": classify_url(hit.url, hit.content_type),
                "content_type": hit.content_type,
                "status": hit.status,
                "content_length": hit.content_length,
            }
            for hit in self.hits
        ]


def pick_audio_url(hits: Iterable[MediaHit]) -> tuple[str, str]:
    """优先独立音频轨，其次纯音频 Content-Type，最后回退视频轨。"""

    candidates = [hit for hit in hits if isinstance(hit, MediaHit) and not hit.is_placeholder]
    for hit in candidates:
        if "media-audio" in hit.url:
            return hit.url, STRATEGY_AUDIO_TRACK
    for hit in candidates:
        if hit.content_type.lower().startswith("audio/"):
            return hit.url, STRATEGY_AUDIO_TYPE
    for hit in candidates:
        if "media-video" in hit.url:
            return hit.url, STRATEGY_VIDEO_TRACK
    if candidates:
        return candidates[0].url, STRATEGY_FALLBACK
    return "", ""


def build_ffmpeg_cmd(
    source: str,
    output_path: str | os.PathLike[str],
    ffmpeg_path: str = "ffmpeg",
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    referer: str = DEFAULT_REFERER,
    cookie_header: str = "",
) -> list[str]:
    """只抽音频轨道，绝不下载视频（``-vn``）。

    ``-headers`` 是 http 协议的输入选项，喂本地文件时 ffmpeg 会直接报
    ``Option headers not found``，因此只对 http(s) 源附加请求头。
    """

    header_lines = [f"User-Agent: {user_agent}", f"Referer: {referer}"]
    if cookie_header:
        probe_lines = header_lines + [f"Cookie: {cookie_header}"]
        if len("\r\n".join(probe_lines).encode("utf-8")) > _MAX_HEADER_BYTES:
            logger.warning(
                "cookie 字段过多，请求头会超过 ffmpeg 的 %d 字节上限（overlong headers），已忽略 cookie",
                _MAX_HEADER_BYTES,
            )
        else:
            header_lines = probe_lines
    headers = "\r\n".join(header_lines) + "\r\n"
    cmd = [ffmpeg_path, "-hide_banner", "-loglevel", "error"]
    if isinstance(source, str) and source.strip().lower().startswith(("http://", "https://")):
        cmd.extend(["-headers", headers])
    cmd.extend(
        [
            "-i",
            source,
            "-vn",
            "-acodec",
            "libmp3lame",
            "-ab",
            "128k",
            "-y",
            str(output_path),
        ]
    )
    return cmd


def extract_audio(
    source: str,
    output_path: str | os.PathLike[str],
    ffmpeg_path: str = "ffmpeg",
    *,
    timeout_s: int = 300,
    cookie_header: str = "",
    user_agent: str = DEFAULT_USER_AGENT,
    referer: str = DEFAULT_REFERER,
) -> dict[str, Any]:
    """用 ffmpeg 把音频流（或本地文件）转成 mp3，返回结构化结果。"""

    if not isinstance(source, str) or not source.strip():
        return {"ok": False, "error_type": "invalid_input", "message": "音频源地址为空"}

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_ffmpeg_cmd(
        source.strip(),
        out_path,
        ffmpeg_path,
        user_agent=user_agent,
        referer=referer,
        cookie_header=cookie_header,
    )
    started = time.perf_counter()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except FileNotFoundError:
        return {"ok": False, "error_type": "asr_error", "message": f"找不到 ffmpeg：{ffmpeg_path}"}
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error_type": "network_timeout",
            "message": f"ffmpeg 抽取音频超时（{timeout_s}s）",
        }
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    if proc.returncode != 0 or not out_path.exists():
        return {
            "ok": False,
            "error_type": "asr_error",
            "message": f"ffmpeg 抽取音频失败（rc={proc.returncode}）",
            "stderr_tail": (proc.stderr or "")[-1200:],
            "elapsed_ms": elapsed_ms,
        }

    size = out_path.stat().st_size
    if size <= 0:
        return {
            "ok": False,
            "error_type": "asr_error",
            "message": "ffmpeg 输出为空文件，音频轨可能不存在",
            "stderr_tail": (proc.stderr or "")[-1200:],
            "elapsed_ms": elapsed_ms,
        }
    return {
        "ok": True,
        "path": str(out_path),
        "bytes": size,
        "elapsed_ms": elapsed_ms,
        "stderr_tail": (proc.stderr or "")[-400:],
    }
