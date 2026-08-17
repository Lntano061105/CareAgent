from __future__ import annotations

import io
import sys
import threading
import unittest
from collections import deque

from smartcare_agent.board_audio import AlsaTurnRecorder
from smartcare_agent.voice_activity import (
    AdaptiveEnergyVad,
    WebRtcVad,
    create_voice_activity_detector,
)


class FakeWebRtcEngine:
    def __init__(self, aggressiveness: int):
        self.aggressiveness = aggressiveness

    def is_speech(self, pcm: bytes, sample_rate: int) -> bool:
        del sample_rate
        return any(pcm)


class FakeWebRtcModule:
    Vad = FakeWebRtcEngine


class SequenceVad:
    backend = "test_vad"

    def __init__(self, decisions: list[bool]):
        self.decisions = deque(decisions)
        self.reset_count = 0

    def reset(self) -> None:
        self.reset_count += 1

    def is_speech(self, pcm: bytes, sample_rate: int, rms: int | None = None) -> bool:
        del pcm, sample_rate, rms
        return self.decisions.popleft() if self.decisions else False

    def status(self):
        return {"backend": self.backend}


class FakeStdout:
    def __init__(self, chunks: list[bytes]):
        self.chunks = deque(chunks)

    def read(self, size: int) -> bytes:
        del size
        return self.chunks.popleft() if self.chunks else b""


class FakeProcess:
    def __init__(self, chunks: list[bytes]):
        self.stdout = FakeStdout(chunks)
        self.stderr = io.BytesIO()
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        del timeout
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode


class VoiceActivityTests(unittest.TestCase):
    def test_auto_selects_webrtc_when_module_is_available(self):
        detector, reason = create_voice_activity_detector(
            "auto",
            energy_threshold=800,
            aggressiveness=3,
            module_loader=lambda name: FakeWebRtcModule,
        )

        self.assertIsInstance(detector, WebRtcVad)
        self.assertEqual(detector.backend, "webrtc")
        self.assertEqual(reason, "")
        self.assertFalse(detector.is_speech(b"\x00\x00" * 320, 16000))
        self.assertTrue(detector.is_speech(b"\x01\x00" * 320, 16000))

    def test_auto_falls_back_to_adaptive_energy_without_optional_module(self):
        def unavailable(name: str):
            raise ModuleNotFoundError(name)

        detector, reason = create_voice_activity_detector(
            "auto",
            energy_threshold=800,
            module_loader=unavailable,
        )

        self.assertIsInstance(detector, AdaptiveEnergyVad)
        self.assertEqual(detector.backend, "adaptive_energy")
        self.assertIn("已使用自适应能量检测", reason)

    def test_adaptive_energy_tracks_quiet_room_noise(self):
        detector = AdaptiveEnergyVad(base_threshold=800, noise_multiplier=2.8)
        quiet = (100).to_bytes(2, "little", signed=True) * 320

        for _ in range(20):
            self.assertFalse(detector.is_speech(quiet, 16000))

        self.assertLess(detector.current_threshold, 800)
        self.assertGreaterEqual(detector.current_threshold, detector.minimum_threshold)

    def test_recorder_uses_vad_decisions_and_keeps_pre_roll(self):
        quiet = b"\x00\x00" * 320
        speech = (1800).to_bytes(2, "little", signed=True) * 320
        decisions = [False] * 3 + [True] * 13 + [False] * 60
        chunks = [quiet] * 3 + [speech] * 13 + [quiet] * 60
        detector = SequenceVad(decisions)
        process = FakeProcess(chunks)
        recorder = AlsaTurnRecorder(
            chunk_frames=320,
            silence_seconds=1.2,
            min_speech_seconds=0.25,
            executable=sys.executable,
            popen_factory=lambda *args, **kwargs: process,
            voice_activity_detector=detector,
        )

        recorded = recorder.record(threading.Event())

        self.assertIsNotNone(recorded)
        self.assertEqual(detector.reset_count, 1)
        self.assertGreater(recorded.duration_seconds, 1.4)
        self.assertEqual(recorder.vad_status()["backend"], "test_vad")


if __name__ == "__main__":
    unittest.main()
