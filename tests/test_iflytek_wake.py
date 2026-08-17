from __future__ import annotations

import io
import tempfile
import threading
import unittest
from pathlib import Path

from smartcare_agent import create_default_agent
from smartcare_agent.board_audio import RecordedAudio
from smartcare_agent.iflytek_wake import (
    MSC_AUDIO_SAMPLE_FIRST,
    IflytekWakeDetector,
    WakeDetection,
)
from smartcare_agent.model_gateway import NullTextModel
from smartcare_agent.voice_runtime import BoardVoiceOutput, BoardVoiceRuntime


class FakeMscEngine:
    def __init__(self):
        self.open_count = 0
        self.begin_count = 0
        self.end_count = 0
        self.finish_count = 0
        self.close_count = 0
        self.statuses: list[int] = []
        self._detection: WakeDetection | None = None

    def open(self):
        self.open_count += 1

    def begin(self):
        self.begin_count += 1
        self._detection = None

    def write(self, pcm: bytes, status: int):
        self.statuses.append(status)
        if pcm:
            self._detection = WakeDetection("小康")

    def take_detection(self, default_keyword: str):
        del default_keyword
        return self._detection

    def finish_audio(self):
        self.finish_count += 1

    def end(self, reason: str = "normal"):
        del reason
        self.end_count += 1

    def close(self):
        self.close_count += 1


class FakeProcess:
    def __init__(self, chunks: list[bytes]):
        self.stdout = FakeStream(chunks)
        self.stderr = io.BytesIO()
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout=None):
        del timeout
        self.returncode = 0
        return 0

    def kill(self):
        self.returncode = -9


class FakeStream:
    def __init__(self, chunks: list[bytes]):
        self.chunks = list(chunks)

    def read(self, size: int) -> bytes:
        del size
        return self.chunks.pop(0) if self.chunks else b""


class ImmediateWakeDetector:
    backend = "iflytek_msc_local"
    keywords = ("小康",)

    def __init__(self):
        self.wait_count = 0
        self.pause_count = 0
        self.resume_count = 0
        self.close_count = 0

    def wait_for_wake(self, stop_event):
        del stop_event
        self.wait_count += 1
        return WakeDetection("小康")

    def pause(self):
        self.pause_count += 1

    def resume(self):
        self.resume_count += 1

    def close(self):
        self.close_count += 1


class FixedRecorder:
    def record(self, stop_event):
        del stop_event
        return RecordedAudio(b"RIFF-request", 16000, 0.8, 1900)


class SilentRecorder:
    def record(self, stop_event):
        del stop_event
        return None


class CountingRecognizer:
    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    def transcribe(self, audio: bytes, sample_rate: int) -> str:
        del audio, sample_rate
        self.calls += 1
        return self.text


class RecordingVoiceOutput:
    def __init__(self):
        self.messages: list[str] = []

    def speak(self, text: str):
        self.messages.append(text)


class FixedSynthesizer:
    def __init__(self):
        self.calls = 0

    def synthesize(self, text: str) -> bytes:
        self.calls += 1
        return f"WAV:{text}".encode()


class RecordingPlayer:
    def __init__(self):
        self.audio: list[bytes] = []

    def play(self, audio: bytes):
        self.audio.append(audio)


class IflytekWakeTests(unittest.TestCase):
    def test_detector_streams_fixed_arecord_pcm_into_local_msc(self):
        engine = FakeMscEngine()
        process = FakeProcess([b"\x01\x00" * 1024])
        detector = IflytekWakeDetector(
            engine,
            capture_device="plughw:CARD=Device,DEV=0",
            popen_factory=lambda *args, **kwargs: process,
            executable_resolver=lambda executable: executable,
        )

        detection = detector.wait_for_wake(threading.Event())

        self.assertEqual(detection, WakeDetection("小康"))
        self.assertEqual(engine.statuses, [MSC_AUDIO_SAMPLE_FIRST])
        self.assertEqual(engine.begin_count, 1)
        self.assertEqual(engine.finish_count, 1)
        self.assertEqual(engine.end_count, 1)
        self.assertEqual(
            detector.command(),
            [
                "arecord", "-q", "-D", "plughw:CARD=Device,DEV=0",
                "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", "16000",
            ],
        )

    def test_local_wake_does_not_send_wake_audio_to_baidu_asr(self):
        with tempfile.TemporaryDirectory() as directory:
            detector = ImmediateWakeDetector()
            recognizer = CountingRecognizer("我今天有点孤单")
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "iflytek_turn.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    FixedRecorder(),
                    recognizer,
                    voice,
                    user_id="voice_user",
                    wake_detector=detector,
                )

                result = runtime.run_once()

                self.assertIsNotNone(result)
                self.assertEqual(recognizer.calls, 1)
                self.assertEqual(detector.wait_count, 1)
                self.assertEqual(voice.messages[0], "我在呢，您慢慢说。")
                self.assertEqual(runtime.last_wake_word, "小康")
                self.assertEqual(runtime.wake_status()["backend"], "iflytek_msc_local")
                self.assertTrue(runtime.wake_status()["local"])
            finally:
                agent.close()

    def test_silence_after_local_wake_gets_one_local_prompt_without_asr_or_agent_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            detector = ImmediateWakeDetector()
            recognizer = CountingRecognizer("这段文字不应被读取")
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "iflytek_silence.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    SilentRecorder(),
                    recognizer,
                    voice,
                    user_id="voice_silence_user",
                    wake_detector=detector,
                )

                result = runtime.run_once()

                self.assertIsNone(result)
                self.assertEqual(recognizer.calls, 0)
                self.assertEqual(voice.messages, [
                    "我在呢，您慢慢说。",
                    "我没有听到您说话。没关系，您再叫一声小康就好。",
                ])
                self.assertEqual(runtime.silence_timeout_count, 1)
                self.assertIsNotNone(runtime.last_silence_timeout_at)
                self.assertEqual(runtime.wake_state, "waiting")
                self.assertEqual(agent.repository.list_sessions("voice_silence_user"), [])
            finally:
                agent.close()

    def test_voice_output_pauses_local_wake_capture_while_speaking(self):
        detector = ImmediateWakeDetector()
        player = RecordingPlayer()
        output = BoardVoiceOutput(FixedSynthesizer(), player, capture_gate=detector)

        output.speak("我在呢")

        self.assertEqual(detector.pause_count, 1)
        self.assertEqual(detector.resume_count, 1)
        self.assertEqual(player.audio, ["WAV:我在呢".encode()])

    def test_fixed_prompt_audio_is_synthesized_once_and_played_each_time(self):
        detector = ImmediateWakeDetector()
        synthesizer = FixedSynthesizer()
        player = RecordingPlayer()
        output = BoardVoiceOutput(synthesizer, player, capture_gate=detector)

        output.speak_cached("我在呢，您慢慢说。")
        output.speak_cached("我在呢，您慢慢说。")

        self.assertEqual(synthesizer.calls, 1)
        self.assertEqual(len(player.audio), 2)
        self.assertEqual(detector.pause_count, 2)
        self.assertEqual(detector.resume_count, 2)


if __name__ == "__main__":
    unittest.main()
