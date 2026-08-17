from __future__ import annotations

import re
from dataclasses import dataclass


_LEADING_COURTESY = re.compile(r"^\s*(?:(?:你好|您好)[\s，,。.!！?？、:：;；\-]*)?")
_SEPARATOR = re.compile(r"^[\s，,。.!！?？、:：;；\-]+")


@dataclass(frozen=True, slots=True)
class WakeWordMatch:
    triggered: bool
    keyword: str = ""
    command: str = ""


@dataclass(frozen=True, slots=True)
class WakeWordMatcher:
    """Deterministic wake gate over an ASR transcript.

    The matcher only decides whether a configured word occurs at the beginning of
    an utterance and removes that prefix. It never plans a task or calls the agent.
    """

    keywords: tuple[str, ...] = ("小康",)

    @classmethod
    def from_config(cls, value: str) -> "WakeWordMatcher":
        words = tuple(
            dict.fromkeys(
                item.strip()
                for item in re.split(r"[,，;；|]", str(value or ""))
                if item.strip()
            )
        )
        return cls(words or ("小康",))

    def match(self, transcript: str) -> WakeWordMatch:
        raw = str(transcript or "").strip()
        if not raw:
            return WakeWordMatch(False)
        candidate = _LEADING_COURTESY.sub("", raw, count=1)
        for keyword in sorted(self.keywords, key=len, reverse=True):
            if not candidate.startswith(keyword):
                continue
            remainder = candidate[len(keyword):]
            # ASR often repeats the wake word once ("小康小康") before the request.
            remainder = remainder.lstrip()
            if remainder.startswith(keyword):
                remainder = remainder[len(keyword):]
            command = _SEPARATOR.sub("", remainder).strip()
            return WakeWordMatch(True, keyword=keyword, command=command)
        return WakeWordMatch(False)
