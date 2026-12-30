"""转写层：SenseVoice 唯一引擎 + 术语替换表。

ADR-0003 定的两件事都在这里落地：
1. 引擎只留 SenseVoice（faster-whisper tiny 不再参与主链路）；
2. 不做逐句断句，只保留 VAD 段级换行。
"""

from .sensevoice import SenseVoiceEngine, transcribe_audio
from .terms import apply_terms, load_term_rules

__all__ = ["SenseVoiceEngine", "transcribe_audio", "apply_terms", "load_term_rules"]
