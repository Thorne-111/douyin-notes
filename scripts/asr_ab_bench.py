"""ASR A/B 基准：同一段抖音音频，对比 faster-whisper tiny 与 sherpa-onnx SenseVoice。

用法：
    py -3 scripts\asr_ab_bench.py --prepare                 # 只抓音频（Playwright + ffmpeg）
    py -3 scripts\asr_ab_bench.py --run                     # 跑两个引擎并出指标
    py -3 scripts\asr_ab_bench.py --prepare --run           # 一条龙

产物：
    <out>/audio.wav            16kHz 单声道
    <out>/tiny.txt             faster-whisper tiny 逐段
    <out>/sensevoice.txt       SenseVoice 逐段
    <out>/metrics.json         量化指标
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_URL = "https://www.douyin.com/video/7693491362343226662"


def _resolve_path(env_key: str, cli_value: str | None, default: str | None = None) -> Path | None:
    """按 命令行参数 > 环境变量 > 默认值 的顺序解析路径，返回 None 表示未配置。"""
    raw = cli_value or os.environ.get(env_key) or default
    return Path(raw) if raw else None


# 这些路径不再硬编码：开源用户通过 --cookies / --model-root / --vad-path 或
# 环境变量 DOUYIN_COOKIES_YML / SENSEVOICE_MODEL_ROOT / SILERO_VAD_PATH 注入。
COOKIES: Path | None = None
MODEL_ROOT: Path | None = None
VAD_PATH: Path | None = None
OUT_DIR: Path | None = None

_ZH_PUNCT = r"""，。！？、；：“”‘’（）《》…—·,\.!\?;:"'()\[\]"""


# ---------------------------------------------------------------- 抓音频
def fetch_audio(url: str, out_wav: Path, cookies_path: Path | None) -> dict:
    """用 Playwright + cookies 拦截真实音频流，再由 ffmpeg 直取 16kHz 单声道 wav。"""

    import yaml
    from playwright.sync_api import sync_playwright

    if cookies_path is None:
        raise RuntimeError(
            "未配置 cookies 文件：请用 --cookies 或环境变量 DOUYIN_COOKIES_YML 指定，"
            "格式为 YAML，顶层键为 cookies: {name: value, ...}"
        )
    cookies = (yaml.safe_load(cookies_path.read_text(encoding="utf-8")) or {}).get("cookies", {}) or {}
    media: list[str] = []

    def on_response(resp):
        try:
            ct = resp.headers.get("content-type", "")
            if any(k in ct for k in ("audio", "video", "octet")):
                media.append(resp.url)
        except Exception:
            pass

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            )
        )
        ctx.add_cookies(
            [
                {"name": k, "value": str(v), "domain": ".douyin.com", "path": "/"}
                for k, v in cookies.items()
                if k and v
            ]
        )
        page = ctx.new_page()
        page.on("response", on_response)
        page.goto(url, timeout=60000, wait_until="domcontentloaded")
        page.wait_for_timeout(9000)
        title = page.title()
        browser.close()

    real = [u for u in media if "uuu_" not in u]
    audio_url = next((u for u in real if "media-audio" in u), None)
    if audio_url is None:
        video_url = next((u for u in real if "media-video" in u), None)
        if video_url is None:
            raise RuntimeError(f"未拦截到媒体流，标题={title}，共 {len(media)} 个响应")
        audio_url = video_url

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    headers = (
        "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36\r\n"
        "Referer: https://www.douyin.com/\r\n"
    )
    cmd = [
        "ffmpeg", "-headers", headers, "-i", audio_url,
        "-vn", "-ar", "16000", "-ac", "1", "-acodec", "pcm_s16le", "-y", str(out_wav),
    ]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
    if done.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败：{done.stderr[-800:]}")
    return {"title": title, "audio_url_kind": "media-audio" if "media-audio" in audio_url else "media-video"}


# ---------------------------------------------------------------- 引擎
def run_tiny(wav: Path) -> dict:
    """faster-whisper 走 numpy 数组喂音频：本机 PyAV 版本与 faster-whisper 不兼容，
    直接传文件路径会报 metadata_errors 类型错误，与线上 extract 脚本的做法保持一致。"""

    import soundfile as sf
    from faster_whisper import WhisperModel

    audio, sr = sf.read(str(wav), dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)

    model = WhisperModel("tiny", device="cpu", compute_type="int8")
    started = time.time()
    segments, info = model.transcribe(audio, language="zh", beam_size=1)
    lines = [s.text.strip() for s in segments if s.text.strip()]
    return {
        "engine": "faster-whisper tiny / int8 / cpu",
        "elapsed": round(time.time() - started, 2),
        "lines": lines,
        "duration": round(len(audio) / sr, 2),
    }


def run_sensevoice(wav: Path, model_root: Path | None, vad_path: Path | None) -> dict:
    import sherpa_onnx
    import soundfile as sf

    if model_root is None:
        raise RuntimeError(
            "未配置 SenseVoice 模型目录：请用 --model-root 或环境变量 SENSEVOICE_MODEL_ROOT 指定"
        )

    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model_root / "model.int8.onnx"),
        tokens=str(model_root / "tokens.txt"),
        num_threads=4,
        use_itn=True,
        language="zh",
        debug=False,
    )

    samples, sr = sf.read(str(wav), dtype="float32")
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    assert sr == 16000, f"采样率 {sr} != 16000"

    started = time.time()
    lines: list[str] = []

    # 优先走 VAD 切段（长音频避免被截断）
    used_vad = False
    if vad_path is not None:
        try:
            cfg = sherpa_onnx.VadModelConfig()
            cfg.silero_vad.model = str(vad_path)
            cfg.silero_vad.min_silence_duration = 0.3
            cfg.silero_vad.min_speech_duration = 0.25
            cfg.sample_rate = 16000
            vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
            window = 16000 // 10  # 100ms
            for start in range(0, len(samples), window):
                vad.accept_waveform(samples[start : start + window])
                while not vad.empty():
                    stream = recognizer.create_stream()
                    stream.accept_waveform(16000, vad.front.samples)
                    recognizer.decode_stream(stream)
                    text = stream.result.text.strip()
                    if text:
                        lines.append(text)
                    vad.pop()
            vad.flush()
            while not vad.empty():
                stream = recognizer.create_stream()
                stream.accept_waveform(16000, vad.front.samples)
                recognizer.decode_stream(stream)
                text = stream.result.text.strip()
                if text:
                    lines.append(text)
                vad.pop()
            used_vad = True
        except Exception as exc:  # VAD 不可用时退回定长切窗
            print(f"[warn] VAD 失败，退回定长切窗：{type(exc).__name__}: {exc}", flush=True)
            lines.clear()
            step = 16000 * 25
            for start in range(0, len(samples), step):
                stream = recognizer.create_stream()
                stream.accept_waveform(16000, samples[start : start + step])
                recognizer.decode_stream(stream)
            text = stream.result.text.strip()
            if text:
                lines.append(text)

    return {
        "engine": "sherpa-onnx SenseVoice int8 / cpu" + ("" if used_vad else " / 定长切窗"),
        "elapsed": round(time.time() - started, 2),
        "lines": lines,
        "duration": round(len(samples) / 16000, 2),
    }


# ---------------------------------------------------------------- 指标
def _plain(text: str) -> str:
    return re.sub(rf"[\s{re.escape(_ZH_PUNCT)}]", "", text)


def metrics(result: dict, duration: float) -> dict:
    text = "".join(result["lines"])
    plain = _plain(text)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]+", text))
    digits = len(re.findall(r"\d+", text))

    # 连续重复片段（幻觉/复读的典型特征）
    max_repeat, repeat_phrase = 1, ""
    for size in (10, 8, 6):
        for i in range(len(plain) - size * 2 + 1):
            unit = plain[i : i + size]
            count, pos = 1, i + size
            while plain[pos : pos + size] == unit:
                count += 1
                pos += size
            if count > max_repeat:
                max_repeat, repeat_phrase = count, unit
        if max_repeat >= 3:
            break

    return {
        "engine": result["engine"],
        "耗时秒": result["elapsed"],
        "音频时长秒": duration,
        "实时率RTF": round(result["elapsed"] / duration, 3) if duration else None,
        "段数": len(result["lines"]),
        "总字符数": len(text),
        "去标点字数": len(plain),
        "汉字数": cjk,
        "英文词数": latin,
        "数字串数": digits,
        "最长连续重复次数": max_repeat,
        "重复片段": repeat_phrase if max_repeat >= 3 else "",
        "平均段长": round(len(plain) / max(len(result["lines"]), 1), 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="ASR A/B 基准：同一段抖音音频对比 faster-whisper tiny 与 sherpa-onnx SenseVoice。"
    )
    ap.add_argument("--url", default=DEFAULT_URL, help="抖音视频链接（默认内置样例）")
    ap.add_argument(
        "--cookies",
        default=None,
        help="抖音 cookies 的 YAML 文件路径（也可通过环境变量 DOUYIN_COOKIES_YML 配置）",
    )
    ap.add_argument(
        "--model-root",
        default=None,
        help="SenseVoice 模型目录（也可通过环境变量 SENSEVOICE_MODEL_ROOT 配置）",
    )
    ap.add_argument(
        "--vad-path",
        default=None,
        help="silero_vad.onnx 路径（可选，也可通过环境变量 SILERO_VAD_PATH 配置）",
    )
    ap.add_argument(
        "--out-dir",
        default=None,
        help="产物输出目录（默认 项目根/logs/asr-ab）",
    )
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--run", action="store_true")
    args = ap.parse_args()

    cookies_path = _resolve_path("DOUYIN_COOKIES_YML", args.cookies)
    model_root = _resolve_path("SENSEVOICE_MODEL_ROOT", args.model_root)
    vad_path = _resolve_path("SILERO_VAD_PATH", args.vad_path)
    out_dir = (
        Path(args.out_dir)
        if args.out_dir
        else Path(__file__).resolve().parent.parent / "logs" / "asr-ab"
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    wav = out_dir / "audio.wav"

    if args.prepare or not wav.exists():
        info = fetch_audio(args.url, wav, cookies_path)
        print(f"[ok] 音频已就绪：{wav} ({wav.stat().st_size/1024/1024:.1f}MB) 标题={info['title'][:40]}")

    if not args.run:
        return 0

    payload: dict = {}
    for name, fn in (
        ("tiny", run_tiny),
        ("sensevoice", lambda w: run_sensevoice(w, model_root, vad_path)),
    ):
        try:
            res = fn(wav)
        except Exception as exc:
            print(f"[fail] {name}: {type(exc).__name__}: {exc}", flush=True)
            payload[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            continue
        (out_dir / f"{name}.txt").write_text("\n".join(res["lines"]), encoding="utf-8")
        payload[name] = {"ok": True, "metrics": metrics(res, res["duration"]), "lines": res["lines"]}
        print(json.dumps(payload[name]["metrics"], ensure_ascii=False, indent=2), flush=True)

    if all(v.get("ok") for v in payload.values()) and len(payload) == 2:
        import difflib

        a = _plain("".join(payload["tiny"]["lines"]))
        b = _plain("".join(payload["sensevoice"]["lines"]))
        payload["对比"] = {
            "去标点字数比值_sensevoice_除以_tiny": round(len(b) / max(len(a), 1), 2),
            "两版文本相似度": round(difflib.SequenceMatcher(None, a, b).ratio(), 3),
        }
        print(json.dumps(payload["对比"], ensure_ascii=False, indent=2))
    for v in payload.values():
        v.pop("lines", None)
    (out_dir / "metrics.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
