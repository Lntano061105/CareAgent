from __future__ import annotations

import importlib
import math
from array import array
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


class VoiceActivityDetector(Protocol):
    """Small boundary used by the board recorder to classify one PCM frame."""

    backend: str

    def reset(self) -> None: ...

    def is_speech(self, pcm: bytes, sample_rate: int, rms: int | None = None) -> bool: ...

    def status(self) -> dict[str, Any]: ...


def pcm16_rms(data: bytes) -> int:
    if len(data) < 2:
        return 0
    usable = data[: len(data) - (len(data) % 2)]
    samples = array("h")
    samples.frombytes(usable)
    if not samples:
        return 0
    return int(math.sqrt(sum(int(sample) * int(sample) for sample in samples) / len(samples)))


@dataclass(slots=True)
class AdaptiveEnergyVad:
    """Dependency-free VAD fallback that follows the measured room noise floor."""

    base_threshold: int = 800
    noise_multiplier: float = 2.8
    adaptation_rate: float = 0.08
    minimum_threshold: int = 120
    backend: str = field(default="adaptive_energy", init=False)
    noise_floor: float = field(default=0.0, init=False)
    current_threshold: int = field(default=800, init=False)
    observed_frames: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.base_threshold <= 0:
            raise ValueError("VAD能量阈值必须大于0")
        if self.noise_multiplier <= 1.0:
            raise ValueError("VAD底噪倍率必须大于1")
        self.current_threshold = self.base_threshold

    def reset(self) -> None:
        # Keep the learned room noise between turns; this makes later turns adapt
        # immediately while still allowing slow changes in fan/television noise.
        self.current_threshold = self._threshold()

    def is_speech(self, pcm: bytes, sample_rate: int, rms: int | None = None) -> bool:
        del sample_rate
        level = pcm16_rms(pcm) if rms is None else max(0, int(rms))
        threshold = self._threshold()
        speech = level >= threshold
        self.observed_frames += 1
        if not speech:
            if self.noise_floor <= 0:
                self.noise_floor = float(level)
            else:
                rate = self.adaptation_rate
                self.noise_floor = (1.0 - rate) * self.noise_floor + rate * level
            self.current_threshold = self._threshold()
        return speech

    def _threshold(self) -> int:
        if self.noise_floor <= 0:
            return self.base_threshold
        dynamic = int(round(self.noise_floor * self.noise_multiplier))
        upper_bound = self.base_threshold * 4
        return max(self.minimum_threshold, min(dynamic, upper_bound))

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "noise_floor_rms": round(self.noise_floor, 1),
            "current_threshold_rms": self.current_threshold,
            "observed_frames": self.observed_frames,
        }


@dataclass(slots=True)
class WebRtcVad:
    """WebRTC's lightweight speech/non-speech classifier."""

    aggressiveness: int = 2
    module: Any = field(default=None, repr=False)
    backend: str = field(default="webrtc", init=False)
    _engine: Any = field(default=None, init=False, repr=False)
    observed_frames: int = field(default=0, init=False)
    speech_frames: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.aggressiveness not in {0, 1, 2, 3}:
            raise ValueError("WebRTC VAD灵敏度只能是0至3")
        module = self.module or importlib.import_module("webrtcvad")
        self._engine = module.Vad(self.aggressiveness)

    def reset(self) -> None:
        return None

    def is_speech(self, pcm: bytes, sample_rate: int, rms: int | None = None) -> bool:
        del rms
        duration_ms = len(pcm) * 1000 / (2 * sample_rate)
        if sample_rate not in {8000, 16000, 32000, 48000} or round(duration_ms) not in {10, 20, 30}:
            raise ValueError("WebRTC VAD只接受8/16/32/48kHz的10、20或30毫秒PCM帧")
        speech = bool(self._engine.is_speech(pcm, sample_rate))
        self.observed_frames += 1
        if speech:
            self.speech_frames += 1
        return speech

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "aggressiveness": self.aggressiveness,
            "observed_frames": self.observed_frames,
            "speech_frames": self.speech_frames,
        }


def create_voice_activity_detector(
    requested_backend: str,
    *,
    energy_threshold: int,
    aggressiveness: int = 2,
    noise_multiplier: float = 2.8,
    module_loader: Callable[[str], Any] = importlib.import_module,
) -> tuple[VoiceActivityDetector, str]:
    """Select WebRTC when available and retain a deterministic local fallback."""

    requested = requested_backend.strip().lower().replace("-", "_") or "auto"
    fallback = AdaptiveEnergyVad(
        base_threshold=energy_threshold,
        noise_multiplier=noise_multiplier,
    )
    if requested in {"adaptive", "adaptive_energy", "energy"}:
        return fallback, ""
    if requested not in {"auto", "webrtc", "webrtcvad"}:
        raise ValueError("SMARTCARE_AUDIO_VAD_BACKEND只能是auto、webrtc或adaptive_energy")
    if aggressiveness not in {0, 1, 2, 3}:
        raise ValueError("WebRTC VAD灵敏度只能是0至3")
    try:
        module = module_loader("webrtcvad")
        return WebRtcVad(aggressiveness=aggressiveness, module=module), ""
    except (ImportError, ModuleNotFoundError, OSError, AttributeError, RuntimeError) as exc:
        return fallback, f"WebRTC VAD不可用，已使用自适应能量检测：{type(exc).__name__}"
