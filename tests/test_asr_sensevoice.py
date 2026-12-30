"""转写层测试：术语替换规则、VAD 优先与定长切窗降级。

不跑真实模型的用例是默认集（快）；真实模型只在 DOUYIN_ASR_E2E=1 时跑。
"""

from __future__ import annotations

from pathlib import Path
import os
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from src.asr.terms import apply_terms, load_term_rules, preview_terms
from src.asr.sensevoice import SenseVoiceEngine, transcribe_audio

FFMPEG = shutil.which("ffmpeg") or ""
MODEL_DIR = Path.home() / "models" / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"


class TermRuleTests(unittest.TestCase):
    LATIN = {"wrong": "TOLKEN", "right": "Token", "is_regex": True, "enabled": True}
    CN = {"wrong": "换决", "right": "幻觉", "is_regex": False, "enabled": True}
    OFF = {"wrong": "罢个", "right": "BUG", "is_regex": False, "enabled": False}

    def test_latin_rule_respects_word_boundary(self):
        text, hits = apply_terms("TOLKEN 不是 tokenizer，tolken 也不是", [self.LATIN])
        self.assertEqual(hits, {"TOLKEN": 2})
        self.assertIn("Token 不是 tokenizer", text)
        self.assertIn("Token 也不是", text)

    def test_chinese_rule_is_literal(self):
        text, hits = apply_terms("这里讲大模型换决问题", [self.CN])
        self.assertEqual(hits, {"换决": 1})
        self.assertEqual(text, "这里讲大模型幻觉问题")

    def test_disabled_rule_is_skipped(self):
        text, hits = apply_terms("这个罢个很难复现", [self.OFF])
        self.assertEqual(hits, {})
        self.assertEqual(text, "这个罢个很难复现")

    def test_empty_and_no_rule(self):
        self.assertEqual(apply_terms("", [self.CN]), ("", {}))
        self.assertEqual(apply_terms("原样", []), ("原样", {}))

    def test_preview_reports_change(self):
        preview = preview_terms("PROMT 写错了", [{"wrong": "PROMT", "right": "Prompt",
                                                  "is_regex": True, "enabled": True}])
        self.assertTrue(preview["changed"])
        self.assertEqual(preview["after"], "Prompt 写错了")
        self.assertEqual(preview["hits"], [{"wrong": "PROMT", "count": 1}])

    def test_load_term_rules_from_sqlite(self):
        from db.migrate import connect, init_db

        with TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "app.db"
            init_db(db_path)
            con = connect(db_path)
            try:
                rules = load_term_rules(con)
                self.assertEqual(len(rules), 14, "18 条种子里有 4 条中文规则默认关闭")
                self.assertTrue(all(rule["enabled"] for rule in rules))
                everything = load_term_rules(con, include_disabled=True)
                self.assertEqual(len(everything), 18)
                text, hits = apply_terms("TOLKEN 与 SKILE", rules)
                self.assertIn("Token", text)
                self.assertIn("Skill", text)
                self.assertEqual(len(hits), 2)
            finally:
                con.close()

    def test_load_term_rules_without_connection(self):
        self.assertEqual(load_term_rules(None), [])


class EngineCheckTests(unittest.TestCase):
    def test_check_reports_missing_model(self):
        engine = SenseVoiceEngine("C:/definitely/missing-model")
        check = engine.check()
        self.assertFalse(check["ok"])
        self.assertFalse(check["model_exists"])
        self.assertEqual(check["bytes"], 0)

    def test_transcribe_without_model_is_structured_error(self):
        result = transcribe_audio("whatever.mp3", model_dir="C:/definitely/missing-model")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "asr_error")

    def test_missing_audio_is_structured_error(self):
        engine = SenseVoiceEngine(MODEL_DIR)
        result = engine.transcribe("C:/definitely/missing.mp3")
        self.assertFalse(result["ok"])
        self.assertIn("音频不存在", result["message"])


@unittest.skipUnless(FFMPEG, "本机没有 ffmpeg")
class AudioConversionTests(unittest.TestCase):
    def test_converts_stereo_44k_to_16k_mono(self):
        with TemporaryDirectory() as temp_dir:
            src = Path(temp_dir) / "tone.wav"
            subprocess_result = __import__("subprocess").run(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=1", "-ac", "2", "-ar", "44100", "-y", str(src)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(subprocess_result.returncode, 0, subprocess_result.stderr)

            engine = SenseVoiceEngine(MODEL_DIR, None, ffmpeg_path=FFMPEG)
            target = Path(temp_dir) / "mono.wav"
            result = engine.ensure_wav(src, target)

            self.assertTrue(result["ok"], result)
            import soundfile as sf

            info = sf.info(str(target))
            self.assertEqual(info.samplerate, 16000)
            self.assertEqual(info.channels, 1)


class VadPathTests(unittest.TestCase):
    def test_vad_failure_falls_back_to_fixed_window(self):
        engine = SenseVoiceEngine(MODEL_DIR, "C:/definitely/missing-vad.onnx")
        decoded: list[int] = []

        class FakeRecognizer:
            def create_stream(self):
                decoded.append(1)
                return FakeStream()

            def decode_stream(self, stream):
                stream.result.text = f"段{len(decoded)}"

        samples = [0.0] * (16000 * 30)  # 30 秒，应切成 2 个 25 秒窗
        with mock.patch("src.asr.sensevoice.SenseVoiceEngine._read_samples", return_value=samples):
            lines, used_vad = engine._decode_with_vad(FakeRecognizer(), samples)

        self.assertFalse(used_vad)
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.startswith("段") for line in lines))


class FakeStream:
    def __init__(self) -> None:
        self.result = mock.Mock()
        self.accepted = 0

    def accept_waveform(self, sample_rate, segment):
        self.accepted += 1


@unittest.skipUnless(os.environ.get("DOUYIN_ASR_E2E") == "1", "真实模型测试需 DOUYIN_ASR_E2E=1")
class RealModelTests(unittest.TestCase):
    def test_transcribes_sample_audio(self):
        audio = Path(__file__).resolve().parent.parent / "logs" / "fetch" / "7693491362343226662.mp3"
        if not audio.exists():
            self.skipTest(f"缺少样本音频：{audio}")
        engine = SenseVoiceEngine(MODEL_DIR, Path.home() / "models" / "silero_vad.onnx")
        result = engine.transcribe(audio)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["used_vad"])
        self.assertGreater(result["segments"], 5)
        self.assertIn("\n", result["text"], "段级换行必须存在")


if __name__ == "__main__":
    unittest.main()
