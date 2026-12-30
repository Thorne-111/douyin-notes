"""SenseVoice 转写：sherpa-onnx + silero VAD 切段，输出「段级换行」的文字稿。

ADR-0003 的三条约定：
1. SenseVoice 是唯一主引擎，faster-whisper 只在 A/B 脚本里保留；
2. 不做逐句断句，只做 VAD 段级换行；
3. 数字不做归一（``use_itn=False``，保持转写原样）。

用法（自测）：
    py -3 -m src.asr.sensevoice --audio logs\\fetch\\7693491362343226662.mp3
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

SAMPLE_RATE = 16000
_DEFAULT_THREADS = 4
# 同一进程内复用模型实例：SenseVoice 加载一次约 1s，任务串行执行时没有必要反复加载。
_ENGINE_CACHE: dict[tuple[str, str, int, bool], Any] = {}


def _load_recognizer(model_dir: Path, num_threads: int, use_itn: bool) -> Any:
    key = (str(model_dir), str(model_dir / "tokens.txt"), num_threads, use_itn)
    cached = _ENGINE_CACHE.get(key)
    if cached is not None:
        return cached
    import sherpa_onnx

    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model_dir / "model.int8.onnx"),
        tokens=str(model_dir / "tokens.txt"),
        num_threads=num_threads,
        use_itn=use_itn,
        language="zh",
        debug=False,
    )
    _ENGINE_CACHE[key] = recognizer
    return recognizer


class SenseVoiceEngine:
    """把一段音频转成「段级换行」的文字稿。"""

    def __init__(
        self,
        model_dir: str | Path,
        vad_path: str | Path | None = None,
        *,
        ffmpeg_path: str = "ffmpeg",
        num_threads: int = _DEFAULT_THREADS,
        use_itn: bool = False,
    ) -> None:
        self.model_dir = Path(model_dir).expanduser()
        self.vad_path = Path(vad_path).expanduser() if vad_path else None
        self.ffmpeg_path = ffmpeg_path
        self.num_threads = num_threads
        self.use_itn = use_itn

    # ---------------------------------------------------------------- 前置检查
    def check(self) -> dict[str, Any]:
        model_file = self.model_dir / "model.int8.onnx"
        tokens = self.model_dir / "tokens.txt"
        return {
            "ok": model_file.exists() and tokens.exists(),
            "model_dir": str(self.model_dir),
            "model_exists": model_file.exists(),
            "tokens_exists": tokens.exists(),
            "vad_exists": bool(self.vad_path and self.vad_path.exists()),
            "bytes": model_file.stat().st_size if model_file.exists() else 0,
        }

    # ---------------------------------------------------------------- 音频准备
    def ensure_wav(self, source: str | Path, target: str | Path | None = None) -> dict[str, Any]:
        """把任意音频（mp3/m4a/wav）转成 16kHz 单声道 wav；已是目标格式时直接返回。"""

        src = Path(source)
        if not src.exists():
            return {"ok": False, "error_type": "asr_error", "message": f"音频不存在：{src}"}
        out = Path(target) if target else src.with_suffix(".16k.wav")
        if src.suffix.lower() == ".wav" and out == src:
            return {"ok": True, "path": str(src), "converted": False}

        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            "-acodec",
            "pcm_s16le",
            "-y",
            str(out),
        ]
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        except FileNotFoundError:
            return {"ok": False, "error_type": "asr_error", "message": f"找不到 ffmpeg：{self.ffmpeg_path}"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error_type": "network_timeout", "message": "音频转 wav 超时"}
        if done.returncode != 0 or not out.exists():
            return {
                "ok": False,
                "error_type": "asr_error",
                "message": "音频转 wav 失败",
                "stderr_tail": (done.stderr or "")[-800:],
            }
        return {"ok": True, "path": str(out), "converted": True, "bytes": out.stat().st_size}

    # ---------------------------------------------------------------- 转写
    def _read_samples(self, wav_path: Path) -> Any:
        import soundfile as sf

        samples, sr = sf.read(str(wav_path), dtype="float32")
        if getattr(samples, "ndim", 1) > 1:
            samples = samples.mean(axis=1)
        if sr != SAMPLE_RATE:
            raise ValueError(f"采样率 {sr} != {SAMPLE_RATE}，请先用 ffmpeg 转码")
        return samples

    def _decode_with_vad(self, recognizer: Any, samples: Any) -> tuple[list[str], bool]:
        """VAD 切段后逐段识别；VAD 不可用时退回 25 秒定长窗，并标记 used_vad=False。"""

        import sherpa_onnx

        lines: list[str] = []
        try:
            if not (self.vad_path and self.vad_path.exists()):
                raise FileNotFoundError("VAD 模型不存在")
            cfg = sherpa_onnx.VadModelConfig()
            cfg.silero_vad.model = str(self.vad_path)
            cfg.silero_vad.min_silence_duration = 0.3
            cfg.silero_vad.min_speech_duration = 0.25
            cfg.sample_rate = SAMPLE_RATE
            vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
            window = SAMPLE_RATE // 10  # 100ms 一喂，避免一次性塞满缓冲
            for start in range(0, len(samples), window):
                vad.accept_waveform(samples[start : start + window])
                while not vad.empty():
                    text = self._decode_segment(recognizer, vad.front.samples)
                    if text:
                        lines.append(text)
                    vad.pop()
            vad.flush()
            while not vad.empty():
                text = self._decode_segment(recognizer, vad.front.samples)
                if text:
                    lines.append(text)
                vad.pop()
            return lines, True
        except Exception as exc:  # VAD 挂了也要出字稿，宁可切窗不丢内容
            print(f"[warn] VAD 不可用，退回定长切窗：{type(exc).__name__}: {exc}", file=sys.stderr)
            lines.clear()
            step = SAMPLE_RATE * 25
            for start in range(0, len(samples), step):
                text = self._decode_segment(recognizer, samples[start : start + step])
                if text:
                    lines.append(text)
            return lines, False

    def _decode_segment(self, recognizer: Any, segment: Any) -> str:
        stream = recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, segment)
        recognizer.decode_stream(stream)
        return stream.result.text.strip()

    def transcribe(self, audio_path: str | Path, *, keep_wav: bool = False) -> dict[str, Any]:
        """转写入口：返回 ``{ok, lines, text, duration_s, elapsed_ms, used_vad}``。"""

        check = self.check()
        if not check["ok"]:
            return {
                "ok": False,
                "error_type": "asr_error",
                "message": f"SenseVoice 模型不完整：{self.model_dir}",
                "check": check,
            }

        wav_result = self.ensure_wav(audio_path)
        if not wav_result.get("ok"):
            return wav_result
        wav_path = Path(wav_result["path"])

        started = time.perf_counter()
        try:
            recognizer = _load_recognizer(self.model_dir, self.num_threads, self.use_itn)
            samples = self._read_samples(wav_path)
            lines, used_vad = self._decode_with_vad(recognizer, samples)
        except Exception as exc:
            return {
                "ok": False,
                "error_type": "asr_error",
                "message": f"SenseVoice 转写失败：{type(exc).__name__}: {exc}",
                "check": check,
            }
        finally:
            if wav_result.get("converted") and not keep_wav:
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError:
                    pass

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        text = "\n".join(line for line in lines if line)
        return {
            "ok": True,
            "lines": lines,
            "text": text,
            "chars": len(text),
            "segments": len(lines),
            "duration_s": round(len(samples) / SAMPLE_RATE, 2),
            "elapsed_ms": elapsed_ms,
            "rtf": round(elapsed_ms / 1000 / (len(samples) / SAMPLE_RATE), 3)
            if len(samples)
            else None,
            "used_vad": used_vad,
            "engine": "sherpa-onnx SenseVoice int8 / cpu",
            "model": self.model_dir.name,
        }


def transcribe_audio(
    audio_path: str | Path,
    *,
    model_dir: str | Path,
    vad_path: str | Path | None = None,
    ffmpeg_path: str = "ffmpeg",
    num_threads: int = _DEFAULT_THREADS,
) -> dict[str, Any]:
    """一步到位的函数式入口，供任务流水线调用。"""

    engine = SenseVoiceEngine(
        model_dir, vad_path, ffmpeg_path=ffmpeg_path, num_threads=num_threads
    )
    return engine.transcribe(audio_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SenseVoice 转写自测")
    parser.add_argument("--audio", required=True)
    parser.add_argument("--model-dir", default=str(Path.home() / "models"
                                                 / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"))
    parser.add_argument("--vad", default=str(Path.home() / "models" / "silero_vad.onnx"))
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--with-terms", action="store_true", help="顺带套用库里的术语替换表")
    args = parser.parse_args(argv)

    engine = SenseVoiceEngine(args.model_dir, args.vad, ffmpeg_path=args.ffmpeg)
    started = time.perf_counter()
    result = engine.transcribe(args.audio)
    wall = round(time.perf_counter() - started, 2)

    if result.get("ok") and args.with_terms:
        try:
            from db.migrate import connect

            from .terms import apply_terms, load_term_rules

            con = connect()
            rules = load_term_rules(con)
            con.close()
            cleaned, hits = apply_terms(result["text"], rules)
            result["terms"] = {"hits": hits, "changed": cleaned != result["text"]}
            result["text_cleaned"] = cleaned
        except Exception as exc:  # 术语表读不到不影响转写结果
            result["terms"] = {"error": str(exc)}

    printable = dict(result)
    printable.pop("lines", None)
    printable["wall_s"] = wall
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    if result.get("ok"):
        print("\n=== 文字稿（段级换行）===")
        print(result.get("text_cleaned") or result.get("text"))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
