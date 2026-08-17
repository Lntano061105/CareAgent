from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol


class SpeechRecognizer(Protocol):
    """Online ASR boundary.  No offline ASR implementation is claimed here."""

    def transcribe(self, audio: bytes, sample_rate: int) -> str: ...


class SpeechSynthesizer(Protocol):
    """Online TTS boundary.  Deployment projects supply their cloud adapter."""

    def synthesize(self, text: str) -> bytes: ...


class VoiceOutput(Protocol):
    """Immediate voice-delivery boundary used by background notifications."""

    def speak(self, text: str) -> None: ...


@dataclass(slots=True)
class SynthesizedVoiceOutput:
    synthesizer: SpeechSynthesizer
    audio_player: Callable[[bytes], None]

    def speak(self, text: str) -> None:
        self.audio_player(self.synthesizer.synthesize(text))


@dataclass(slots=True)
class SpeechTurn:
    transcript: str
    response_text: str
    response_audio: bytes | None = None
