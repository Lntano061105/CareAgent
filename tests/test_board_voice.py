from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from smartcare_agent import create_default_agent
from smartcare_agent.board_audio import AlsaTurnRecorder, BoardAudioPlayer, RecordedAudio
from smartcare_agent.model_gateway import NullTextModel
from smartcare_agent.models import AgentResult, Intent
from smartcare_agent.safety import SafetyTriage
from smartcare_agent.speech_baidu import (
    BAIDU_ASR_URL,
    BAIDU_TTS_URL,
    BaiduSpeechRecognizer,
    BaiduSpeechSynthesizer,
    BaiduTokenProvider,
)
from smartcare_agent.voice_runtime import (
    BoardVoiceRuntime,
    ForegroundAwareNotificationVoiceOutput,
)
from smartcare_agent.voice_filter import VoiceTranscriptFilter
from smartcare_agent.wake_word import WakeWordMatcher


class FakeResponse:
    def __init__(self, payload: bytes, content_type: str = "application/json"):
        self.payload = payload
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self) -> bytes:
        return self.payload


class RecordingOpener:
    def __init__(self, responses: list[FakeResponse]):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        return self.responses.pop(0)


class FixedRecorder:
    def record(self, stop_event):
        return RecordedAudio(b"RIFF-test", 16000, 0.8, 1900)


class FixedRecognizer:
    def __init__(self, text: str):
        self.text = text

    def transcribe(self, audio: bytes, sample_rate: int) -> str:
        return self.text


class SequenceRecorder:
    def __init__(self, count: int):
        self.remaining = count

    def record(self, stop_event):
        if self.remaining <= 0:
            return None
        self.remaining -= 1
        return RecordedAudio(b"RIFF-test", 16000, 0.8, 1900)


class SequenceRecognizer:
    def __init__(self, texts: list[str]):
        self.texts = list(texts)

    def transcribe(self, audio: bytes, sample_rate: int) -> str:
        return self.texts.pop(0)


class RecordingVoiceOutput:
    def __init__(self):
        self.messages: list[str] = []

    def speak(self, text: str) -> None:
        self.messages.append(text)


class BlockingAcknowledgementVoiceOutput:
    def __init__(self):
        self.messages: list[str] = []
        self.acknowledgement_started = threading.Event()
        self.release_acknowledgement = threading.Event()

    def speak(self, text: str) -> None:
        self.messages.append(text)
        if text == "好的，我听到了，您稍等。":
            self.acknowledgement_started.set()
            self.release_acknowledgement.wait(timeout=3)


class ObservingAgent:
    def __init__(self):
        self.safety = SafetyTriage()
        self.started = threading.Event()
        self.last_request = None

    def run(self, request):
        self.last_request = request
        self.started.set()
        return AgentResult(
            answer="我已经处理好了。",
            intent=Intent.GENERAL_CHAT,
            session_id="parallel-session",
            request_id=request.request_id,
        )


class BoardVoiceTests(unittest.TestCase):
    def test_transcript_filter_drops_fillers_but_keeps_short_meaningful_requests(self):
        transcript_filter = VoiceTranscriptFilter()

        for text in ("嗯嗯嗯嗯。", "嗯切。", "啊……", "谢谢观看"):
            with self.subTest(text=text):
                self.assertFalse(transcript_filter.evaluate(text).accepted)
        for text in ("救命", "胸痛", "头晕", "香港", "好的", "嗯，我胸痛"):
            with self.subTest(text=text):
                self.assertTrue(transcript_filter.evaluate(text).accepted)

    def test_noise_after_wake_is_reprompted_without_entering_agent_or_session(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "wake_noise_filter.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    SequenceRecorder(2),
                    SequenceRecognizer(["小康", "嗯嗯嗯嗯。"]),
                    voice,
                    user_id="voice_noise_user",
                    wake_matcher=WakeWordMatcher(),
                )

                result = runtime.run_once()

                self.assertIsNone(result)
                self.assertEqual(runtime.last_transcript, "")
                self.assertEqual(runtime.filtered_transcript_count, 1)
                self.assertEqual(runtime.last_filter_reason, "filler_only")
                self.assertEqual(runtime.wake_state, "waiting")
                self.assertEqual(agent.repository.list_sessions("voice_noise_user"), [])
                self.assertEqual(voice.messages, [
                    "我在呢，您慢慢说。",
                    "我刚才只听到一点杂音。请再叫一声小康，慢慢说一遍就好。",
                ])
            finally:
                agent.close()

    def test_noise_without_wake_is_silently_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "direct_noise_filter.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    FixedRecorder(),
                    FixedRecognizer("嗯切。"),
                    voice,
                    user_id="direct_noise_user",
                )

                result = runtime.run_once()

                self.assertIsNone(result)
                self.assertEqual(voice.messages, [])
                self.assertEqual(runtime.filter_status()["filtered_count"], 1)
                self.assertEqual(agent.repository.list_sessions("direct_noise_user"), [])
            finally:
                agent.close()

    def test_wake_matcher_accepts_natural_prefix_and_keeps_following_command(self):
        matcher = WakeWordMatcher.from_config("小康,小安")

        exact = matcher.match("小康。")
        combined = matcher.match("你好，小康小康，五分钟后提醒我喝水")

        self.assertTrue(exact.triggered)
        self.assertEqual(exact.command, "")
        self.assertTrue(combined.triggered)
        self.assertEqual(combined.keyword, "小康")
        self.assertEqual(combined.command, "五分钟后提醒我喝水")

    def test_wake_mode_ignores_utterance_without_wake_word(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "wake_ignore.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    FixedRecorder(),
                    FixedRecognizer("今天外面天气不错"),
                    voice,
                    wake_matcher=WakeWordMatcher(),
                )

                result = runtime.run_once()

                self.assertIsNone(result)
                self.assertEqual(voice.messages, [])
                self.assertEqual(runtime.wake_count, 0)
                self.assertEqual(runtime.last_transcript, "")
                self.assertEqual(runtime.wake_state, "waiting")
            finally:
                agent.close()

    def test_wake_then_request_runs_one_agent_turn_and_returns_to_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "wake_turn.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    SequenceRecorder(2),
                    SequenceRecognizer(["小康", "我今天有点孤单"]),
                    voice,
                    user_id="voice_user",
                    wake_matcher=WakeWordMatcher(),
                )

                result = runtime.run_once()

                self.assertIsNotNone(result)
                self.assertEqual(voice.messages[0], "我在呢，您慢慢说。")
                self.assertEqual(voice.messages[1], "好的，我听到了，您稍等。")
                self.assertEqual(voice.messages[-1], result.answer)
                self.assertEqual(runtime.last_wake_word, "小康")
                self.assertEqual(runtime.last_transcript, "我今天有点孤单")
                self.assertEqual(runtime.wake_count, 1)
                self.assertEqual(runtime.wake_state, "waiting")
            finally:
                agent.close()

    def test_wake_word_and_request_in_one_utterance_do_not_play_extra_wake_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "wake_combined.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    FixedRecorder(),
                    FixedRecognizer("小康，我今天有点孤单"),
                    voice,
                    user_id="voice_user",
                    wake_matcher=WakeWordMatcher(),
                )

                result = runtime.run_once()

                self.assertIsNotNone(result)
                self.assertNotIn("我在呢，您慢慢说。", voice.messages)
                self.assertEqual(voice.messages[0], "好的，我听到了，您稍等。")
                self.assertEqual(runtime.last_transcript, "我今天有点孤单")
                self.assertEqual(runtime.wake_state, "waiting")
            finally:
                agent.close()

    def test_emergency_after_wake_still_skips_generic_acknowledgement(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "wake_emergency.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    SequenceRecorder(2),
                    SequenceRecognizer(["小康", "我胸痛而且呼吸困难"]),
                    voice,
                    user_id="voice_user",
                    wake_matcher=WakeWordMatcher(),
                )

                result = runtime.run_once()

                self.assertIsNotNone(result)
                self.assertEqual(result.risk_level.value, "emergency")
                self.assertEqual(voice.messages, ["我在呢，您慢慢说。", result.answer])
            finally:
                agent.close()

    def test_arecord_command_is_fixed_and_uses_configured_capture_device(self):
        recorder = AlsaTurnRecorder(capture_device="plughw:CARD=Device,DEV=0")
        self.assertEqual(
            recorder.command(),
            [
                "arecord", "-q", "-D", "plughw:CARD=Device,DEV=0",
                "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", "16000",
            ],
        )

    def test_aplay_command_is_fixed_and_uses_configured_playback_device(self):
        player = BoardAudioPlayer(playback_device="plughw:CARD=Device,DEV=0")
        self.assertEqual(
            player.command("aplay"),
            ["aplay", "-q", "-D", "plughw:CARD=Device,DEV=0"],
        )

    def test_baidu_asr_uses_fixed_endpoint_and_returns_first_transcript(self):
        token_opener = RecordingOpener([
            FakeResponse(json.dumps({"access_token": "fake-token", "expires_in": 3600}).encode())
        ])
        asr_opener = RecordingOpener([
            FakeResponse(json.dumps({"err_no": 0, "result": ["晚上七点提醒我散步"]}, ensure_ascii=False).encode())
        ])
        tokens = BaiduTokenProvider("fake-api", "fake-secret", urlopen=token_opener)
        recognizer = BaiduSpeechRecognizer(tokens, urlopen=asr_opener)

        text = recognizer.transcribe(b"RIFF-fake-wav", 16000)

        self.assertEqual(text, "晚上七点提醒我散步")
        self.assertEqual(asr_opener.requests[0][0].full_url, BAIDU_ASR_URL)
        body = json.loads(asr_opener.requests[0][0].data.decode("utf-8"))
        self.assertEqual(body["token"], "fake-token")
        self.assertEqual(body["rate"], 16000)

    def test_baidu_tts_uses_fixed_endpoint_and_returns_wav(self):
        token_opener = RecordingOpener([
            FakeResponse(json.dumps({"access_token": "fake-token", "expires_in": 3600}).encode())
        ])
        tts_opener = RecordingOpener([FakeResponse(b"RIFF-fake-wav", "audio/wav")])
        tokens = BaiduTokenProvider("fake-api", "fake-secret", urlopen=token_opener)
        synthesizer = BaiduSpeechSynthesizer(tokens, urlopen=tts_opener)

        audio = synthesizer.synthesize("张阿姨，该下楼散步啦。")

        self.assertEqual(audio, b"RIFF-fake-wav")
        self.assertEqual(tts_opener.requests[0][0].full_url, BAIDU_TTS_URL)
        self.assertIn("tex=", tts_opener.requests[0][0].data.decode("utf-8"))

    def test_routine_voice_turn_acknowledges_then_speaks_agent_answer(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "voice.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    FixedRecorder(),
                    FixedRecognizer("我今天有点孤单"),
                    voice,
                    user_id="voice_user",
                )
                result = runtime.run_once()
                self.assertIsNotNone(result)
                self.assertEqual(voice.messages[0], "好的，我听到了，您稍等。")
                self.assertEqual(voice.messages[-1], result.answer)
                self.assertEqual(runtime.last_transcript, "我今天有点孤单")
                self.assertEqual(runtime.wake_status()["state"], "waiting")
                self.assertIsNotNone(runtime.last_asr_latency_ms)
                self.assertIsNotNone(runtime.last_agent_latency_ms)
                self.assertIsNotNone(runtime.last_answer_latency_ms)
            finally:
                agent.close()

    def test_routine_acknowledgement_overlaps_agent_work_but_finishes_before_answer(self):
        voice = BlockingAcknowledgementVoiceOutput()
        agent = ObservingAgent()
        runtime = BoardVoiceRuntime(
            agent,
            FixedRecorder(),
            FixedRecognizer("陪我聊聊天"),
            voice,
        )
        result_holder = []
        thread = threading.Thread(target=lambda: result_holder.append(runtime.run_once()))
        thread.start()
        try:
            self.assertTrue(voice.acknowledgement_started.wait(timeout=1))
            self.assertTrue(
                agent.started.wait(timeout=1),
                "Agent应在受理话术播放期间并行工作",
            )
        finally:
            voice.release_acknowledgement.set()
            thread.join(timeout=3)

        self.assertFalse(thread.is_alive())
        self.assertEqual(voice.messages, [
            "好的，我听到了，您稍等。",
            "我已经处理好了。",
        ])
        self.assertEqual(result_holder[0].session_id, "parallel-session")
        self.assertTrue(agent.last_request.metadata["defer_capability_wait"])
        self.assertEqual(runtime.wake_status()["state_label"], "待唤醒")

    def test_background_notification_waits_until_foreground_voice_turn_finishes(self):
        voice = RecordingVoiceOutput()
        foreground_turn_lock = threading.RLock()
        notification_output = ForegroundAwareNotificationVoiceOutput(
            voice,
            foreground_turn_lock,
        )
        delivered = threading.Event()

        foreground_turn_lock.acquire()
        thread = threading.Thread(target=lambda: (
            notification_output.speak("后台技能已经准备好了。"),
            delivered.set(),
        ))
        thread.start()
        try:
            self.assertFalse(delivered.wait(timeout=0.1))
            self.assertEqual(voice.messages, [])
        finally:
            foreground_turn_lock.release()
            thread.join(timeout=1)

        self.assertTrue(delivered.is_set())
        self.assertEqual(voice.messages, ["后台技能已经准备好了。"])

    def test_emergency_voice_turn_skips_generic_acknowledgement(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "emergency_voice.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                runtime = BoardVoiceRuntime(
                    agent,
                    FixedRecorder(),
                    FixedRecognizer("我胸痛而且呼吸困难"),
                    voice,
                    user_id="voice_user",
                )
                result = runtime.run_once()
                self.assertIsNotNone(result)
                self.assertEqual(result.risk_level.value, "emergency")
                self.assertEqual(voice.messages, [result.answer])
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
