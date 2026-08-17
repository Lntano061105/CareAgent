from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TranscriptFilterDecision:
    accepted: bool
    normalized: str
    reason: str = ""


@dataclass(frozen=True, slots=True)
class VoiceTranscriptFilter:
    """Drop obvious ASR noise before it can enter the agent or memory."""

    enabled: bool = True
    min_meaningful_characters: int = 2

    _filler_characters = frozenset("嗯啊哦噢呃额唔哼哈呵诶欸哎唉呀哇咳啧嘘")
    _known_noise_phrases = frozenset({
        "嗯切", "嗯嗯切", "嗯哼切", "哼切", "啊切", "呃切", "额切",
    })
    _asr_hallucination_markers = (
        "字幕由", "谢谢观看", "感谢观看", "点赞订阅", "欢迎收看", "本期视频", "下期再见",
    )

    def evaluate(self, text: str) -> TranscriptFilterDecision:
        normalized = unicodedata.normalize("NFKC", str(text or "")).strip()
        if not self.enabled:
            return TranscriptFilterDecision(bool(normalized), normalized)

        compact = "".join(
            character
            for character in normalized
            if character.isalnum() or "\u4e00" <= character <= "\u9fff"
        )
        if len(compact) < self.min_meaningful_characters:
            return TranscriptFilterDecision(False, "", "too_short")
        if compact in self._known_noise_phrases:
            return TranscriptFilterDecision(False, "", "known_noise_phrase")
        if compact and all(character in self._filler_characters for character in compact):
            return TranscriptFilterDecision(False, "", "filler_only")
        if any(marker in compact for marker in self._asr_hallucination_markers):
            return TranscriptFilterDecision(False, "", "known_asr_hallucination")
        if re.fullmatch(r"(?:en|em|um|uh|hm|hmm|ah|oh)+", compact, re.IGNORECASE):
            return TranscriptFilterDecision(False, "", "latin_filler_only")
        return TranscriptFilterDecision(True, normalized)
