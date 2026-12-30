"""一次浏览器会话同时取元数据、页面文本和音频流地址，再交给 ffmpeg 只抽音频。

Web 版的阶段 ``fetch_meta`` / ``page_text`` / ``transcript`` 的前半段都由这里完成。
旧实现是两次 Playwright 启动（元数据一次 63s，外部脚本再一次 49s），本模块合并为一次，
并把抓流结果写成探针，方便抖音改版后一眼定位。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Mapping

from ..browser_fetcher import fetch_metadata_via_browser
from .audio_stream import MediaCollector, extract_audio

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]


def load_cookies(path: str | os.PathLike[str] | None) -> tuple[dict[str, str], str]:
    """读 config.yml / cookies.json，返回 (cookies, 错误说明)。空错误表示成功。"""

    if not path:
        return {}, "未配置 cookies 路径"
    file_path = Path(path).expanduser()
    if not file_path.exists():
        return {}, f"cookies 文件不存在：{file_path}"
    try:
        raw = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        return {}, f"读取 cookies 文件失败：{exc}"

    data: Any
    if file_path.suffix.lower() in {".yml", ".yaml"}:
        try:
            import yaml
        except ImportError:
            return {}, "未安装 PyYAML，无法读取 yml 格式的 cookies"
        try:
            data = yaml.safe_load(raw)
        except Exception as exc:
            return {}, f"解析 cookies YAML 失败：{exc}"
    else:
        try:
            data = json.loads(raw)
        except Exception as exc:
            return {}, f"解析 cookies JSON 失败：{exc}"

    if isinstance(data, Mapping) and isinstance(data.get("cookies"), Mapping):
        data = data["cookies"]
    if not isinstance(data, Mapping):
        return {}, "cookies 文件结构不对，应为 {cookies: {...}}"

    cookies = {str(key): str(value) for key, value in data.items() if value not in (None, "")}
    if not cookies:
        return {}, "cookies 文件里没有可用字段"
    return cookies, ""


def _probes_from_collector(collector: MediaCollector, picked_url: str) -> list[dict[str, Any]]:
    probes: list[dict[str, Any]] = []
    for hit in collector.hits:
        probes.append(hit.probe(ok=hit.url == picked_url, note="" if hit.url == picked_url else "未采用"))
    return probes


def fetch_video_page_and_audio(
    aweme_id: str,
    *,
    cookies_path: str | os.PathLike[str] | None = None,
    ffmpeg_path: str = "ffmpeg",
    out_dir: str | os.PathLike[str] | None = None,
    keep_audio: bool = False,
    headless: bool = True,
    timeout_ms: int = 60000,
    media_wait_ms: int = 8000,
    cookies: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """返回 ``{ok, metadata, page_text, audio_url, audio_path, probes, timings}``。

    音频拿不到不算整体失败：``ok`` 仍为 True，但 ``audio_path`` 为空并写入探针，
    由调用方按「降级」处理（GLOSSARY: 增强材料缺失回落到只有元数据的笔记）。
    """

    started = time.perf_counter()
    cookie_error = ""
    if cookies is None:
        cookies, cookie_error = load_cookies(cookies_path)

    collector = MediaCollector()
    browser_started = time.perf_counter()
    metadata = fetch_metadata_via_browser(
        aweme_id,
        headless=headless,
        timeout_ms=timeout_ms,
        media_collector=collector,
        cookies=cookies,
        media_wait_ms=media_wait_ms,
    )
    browser_ms = int((time.perf_counter() - browser_started) * 1000)

    probes: list[dict[str, Any]] = []
    if not isinstance(metadata, dict) or not metadata.get("ok"):
        probes.append(
            {
                "strategy": "browser",
                "ok": False,
                "note": str((metadata or {}).get("message") or "浏览器抓取失败")[:200],
            }
        )
        return {
            "ok": False,
            "aweme_id": aweme_id,
            "error_type": str((metadata or {}).get("error_type") or "browser_error"),
            "message": str((metadata or {}).get("message") or "浏览器抓取失败"),
            "probes": probes,
            "cookie_error": cookie_error,
            "timings": {"browser_ms": browser_ms, "ffmpeg_ms": 0,
                        "total_ms": int((time.perf_counter() - started) * 1000)},
        }

    page_text = metadata.get("page_text") if isinstance(metadata.get("page_text"), str) else ""
    audio_url, strategy = collector.pick()
    probes.extend(_probes_from_collector(collector, audio_url))

    audio_result: dict[str, Any] = {}
    audio_path = ""
    ffmpeg_ms = 0
    if not audio_url:
        probes.append(
            {
                "strategy": "media_audio",
                "ok": False,
                "note": f"未拦到媒体响应（共 {len(collector.hits)} 条，cookie：{'有' if cookies else '无'}）",
            }
        )
        logger.warning("未拦到音频流：aweme_id=%s cookie=%s", aweme_id, bool(cookies))
    else:
        target_dir = Path(out_dir) if out_dir else Path(tempfile.gettempdir()) / "douyin-notes-audio"
        target = target_dir / f"{aweme_id}.mp3"
        # 实测：CDN 是签名 URL，ffmpeg 只带 UA/Referer 即可取到音频；
        # 把 67 个 cookie 拼进请求头会触发 ffmpeg 的 "overlong headers" 直接失败。
        audio_result = extract_audio(
            audio_url,
            target,
            ffmpeg_path,
            cookie_header="",
        )
        ffmpeg_ms = int(audio_result.get("elapsed_ms") or 0)
        if audio_result.get("ok"):
            audio_path = str(audio_result.get("path") or "")
            probes.append(
                {
                    "strategy": "ffmpeg",
                    "ok": True,
                    "audio_bytes": audio_result.get("bytes"),
                    "note": strategy,
                }
            )
        else:
            detail = str(audio_result.get("message") or "抽取音频失败")
            tail = str(audio_result.get("stderr_tail") or "").strip().replace("\n", " | ")
            if tail:
                detail = f"{detail} :: {tail[:300]}"
            probes.append({"strategy": "ffmpeg", "ok": False, "note": detail[:400]})
        if audio_path and not keep_audio:
            # 不留音频时也要等到转写完才删，这里只标记路径，由调用方决定清理时机。
            pass

    return {
        "ok": True,
        "aweme_id": aweme_id,
        "metadata": metadata,
        "page_text": page_text.strip(),
        "audio_url": audio_url,
        "audio_strategy": strategy,
        "audio_path": audio_path,
        "audio_bytes": audio_result.get("bytes") if audio_result else None,
        "cookie_error": cookie_error,
        "probes": probes,
        "timings": {
            "browser_ms": browser_ms,
            "ffmpeg_ms": ffmpeg_ms,
            "total_ms": int((time.perf_counter() - started) * 1000),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="一次会话抓页面+音频流（内嵌抓流自测入口）")
    parser.add_argument("aweme_id")
    parser.add_argument("--cookies", default=None, help="config.yml/json 路径")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--headful", action="store_true", help="打开可见浏览器便于排查")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = fetch_video_page_and_audio(
        args.aweme_id,
        cookies_path=args.cookies,
        ffmpeg_path=args.ffmpeg,
        out_dir=args.out_dir,
        keep_audio=True,
        headless=not args.headful,
    )
    printable = dict(result)
    if isinstance(printable.get("metadata"), dict):
        metadata = dict(printable["metadata"])
        metadata.pop("page_text", None)
        metadata.pop("subtitles", None)
        metadata.pop("comments", None)
        printable["metadata"] = metadata
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
