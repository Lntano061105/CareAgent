from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .agent import CareAgent, create_default_agent
from .board_audio import (
    AlsaTurnRecorder,
    AudioDeviceError,
    BoardAudioPlayer,
    RecordedAudio,
    probe_board_audio,
)
from .config import Settings, load_settings
from .iflytek_wake import (
    IflytekMscEngine,
    IflytekWakeDetector,
    VoiceWakeDetector,
    WakeDetectorError,
)
from .models import AgentRequest, AgentResult
from .speech import SpeechRecognizer, SpeechSynthesizer, VoiceOutput
from .speech_baidu import (
    BaiduSpeechRecognizer,
    BaiduSpeechSynthesizer,
    BaiduTokenProvider,
    SpeechServiceError,
)
from .wake_word import WakeWordMatcher
from .voice_filter import VoiceTranscriptFilter


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class BoardVoiceOutput:
    synthesizer: SpeechSynthesizer
    player: BoardAudioPlayer
    audio_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    capture_gate: VoiceWakeDetector | None = field(default=None, repr=False)
    prompt_cache_limit: int = 8
    synthesis_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _prompt_cache: dict[str, bytes] = field(default_factory=dict, init=False, repr=False)
    last_spoken_at: float | None = field(default=None, init=False)
    last_playback_started_at: float | None = field(default=None, init=False)
    last_synthesis_ms: float | None = field(default=None, init=False)
    last_playback_ms: float | None = field(default=None, init=False)
    last_error: str | None = field(default=None, init=False)

    def speak(self, text: str) -> None:
        self._speak(text, cache_prompt=False)

    def speak_cached(self, text: str) -> None:
        """Cache only fixed system prompts; generated health replies stay uncached."""
        self._speak(text, cache_prompt=True)

    def _speak(self, text: str, *, cache_prompt: bool) -> None:
        gate = self.capture_gate
        paused = False
        try:
            synthesis_started = time.perf_counter()
            with self.synthesis_lock:
                audio = self._prompt_cache.get(text) if cache_prompt else None
                if audio is None:
                    audio = self.synthesizer.synthesize(text)
                    if cache_prompt and len(self._prompt_cache) < self.prompt_cache_limit:
                        self._prompt_cache[text] = audio
            self.last_synthesis_ms = round(
                (time.perf_counter() - synthesis_started) * 1000,
                2,
            )
            if gate is not None:
                gate.pause()
                paused = True
            with self.audio_lock:
                playback_started = time.perf_counter()
                self.last_playback_started_at = time.time()
                self.player.play(audio)
                self.last_playback_ms = round(
                    (time.perf_counter() - playback_started) * 1000,
                    2,
                )
                self.last_spoken_at = time.time()
                self.last_error = None
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if gate is not None and paused:
                gate.resume()

    @property
    def verified(self) -> bool:
        return self.last_spoken_at is not None and self.last_error is None


@dataclass(slots=True)
class ForegroundAwareNotificationVoiceOutput:
    """Defers background notifications until the active user turn has finished."""

    delegate: VoiceOutput
    foreground_turn_lock: threading.RLock = field(repr=False)

    def speak(self, text: str) -> None:
        with self.foreground_turn_lock:
            self.delegate.speak(text)


@dataclass(slots=True)
class BoardSpeechStack:
    recorder: AlsaTurnRecorder
    recognizer: SpeechRecognizer
    voice_output: BoardVoiceOutput


@dataclass(frozen=True, slots=True)
class VoiceWakeSelection:
    detector: VoiceWakeDetector | None = None
    matcher: WakeWordMatcher | None = None
    fallback_reason: str = ""


def create_board_speech_stack(settings: Settings) -> BoardSpeechStack:
    if not settings.speech_api_key or not settings.speech_secret_key:
        raise SpeechServiceError(
            "缺少SMARTCARE_BAIDU_SPEECH_API_KEY/SECRET_KEY（也可使用BAIDU_API_KEY/SECRET_KEY）"
        )
    audio_lock = threading.RLock()
    tokens = BaiduTokenProvider(settings.speech_api_key, settings.speech_secret_key)
    recorder = AlsaTurnRecorder(
        capture_device=settings.audio_capture_device,
        energy_threshold=settings.audio_energy_threshold,
        vad_backend=settings.audio_vad_backend,
        vad_aggressiveness=settings.audio_vad_aggressiveness,
        vad_noise_multiplier=settings.audio_vad_noise_multiplier,
        max_wait_seconds=settings.audio_max_wait_seconds,
        silence_seconds=settings.audio_silence_seconds,
        max_record_seconds=settings.audio_max_record_seconds,
        audio_lock=audio_lock,
    )
    player = BoardAudioPlayer(
        playback_device=settings.audio_playback_device,
        backend=settings.audio_playback_backend,
        audio_lock=audio_lock,
    )
    voice_output = BoardVoiceOutput(
        BaiduSpeechSynthesizer(tokens),
        player,
        audio_lock=audio_lock,
    )
    return BoardSpeechStack(recorder, BaiduSpeechRecognizer(tokens), voice_output)


def configure_voice_wake(
    settings: Settings,
    stack: BoardSpeechStack,
    enabled: bool,
) -> VoiceWakeSelection:
    if not enabled:
        return VoiceWakeSelection()
    matcher = WakeWordMatcher.from_config(settings.voice_wake_words)
    backend = settings.voice_wake_backend.strip().lower().replace("-", "_")
    if backend in {"transcript", "asr", "speech_recognition_gate"}:
        return VoiceWakeSelection(matcher=matcher)
    if backend not in {"iflytek", "iflytek_msc", "msc"}:
        raise WakeDetectorError(
            "SMARTCARE_VOICE_WAKE_BACKEND只能是iflytek或transcript"
        )
    detector = IflytekWakeDetector(
        IflytekMscEngine(
            settings.iflytek_app_id,
            Path(settings.iflytek_msc_library),
            Path(settings.iflytek_wake_resource),
            threshold=settings.iflytek_wake_threshold,
        ),
        keyword=matcher.keywords[0],
        capture_device=settings.audio_capture_device,
        audio_lock=stack.recorder.audio_lock,
    )
    try:
        detector.startup_check()
    except Exception as exc:
        detector.close()
        if not settings.voice_wake_fallback_to_transcript:
            raise
        return VoiceWakeSelection(
            matcher=matcher,
            fallback_reason=f"{type(exc).__name__}: {exc}",
        )
    stack.voice_output.capture_gate = detector
    return VoiceWakeSelection(detector=detector)


@dataclass(slots=True)
class BoardVoiceRuntime:
    agent: CareAgent
    recorder: AlsaTurnRecorder
    recognizer: SpeechRecognizer
    voice_output: VoiceOutput
    user_id: str = "default"
    acknowledge_routine: bool = True
    wake_matcher: WakeWordMatcher | None = None
    wake_detector: VoiceWakeDetector | None = None
    wake_backend_fallback_reason: str = ""
    wake_acknowledgement: str = "我在呢，您慢慢说。"
    silence_feedback_enabled: bool = True
    silence_feedback: str = "我没有听到您说话。没关系，您再叫一声小康就好。"
    routine_acknowledgement: str = "好的，我听到了，您稍等。"
    wake_cooldown_seconds: float = 2.0
    transcript_filter: VoiceTranscriptFilter = field(default_factory=VoiceTranscriptFilter)
    on_turn: Callable[[dict[str, Any]], None] | None = None
    foreground_turn_lock: threading.RLock | None = field(default=None, repr=False)
    session_id: str | None = None
    stop_event: threading.Event = field(default_factory=threading.Event, repr=False)
    last_transcript: str = field(default="", init=False)
    last_recorded_at: float | None = field(default=None, init=False)
    last_turn_at: float | None = field(default=None, init=False)
    last_error: str | None = field(default=None, init=False)
    wake_state: str = field(default="disabled", init=False)
    last_wake_at: float | None = field(default=None, init=False)
    last_wake_word: str = field(default="", init=False)
    wake_count: int = field(default=0, init=False)
    filtered_transcript_count: int = field(default=0, init=False)
    last_filter_reason: str = field(default="", init=False)
    last_filtered_at: float | None = field(default=None, init=False)
    silence_timeout_count: int = field(default=0, init=False)
    last_silence_timeout_at: float | None = field(default=None, init=False)
    last_asr_latency_ms: float | None = field(default=None, init=False)
    last_agent_latency_ms: float | None = field(default=None, init=False)
    last_answer_latency_ms: float | None = field(default=None, init=False)
    last_acknowledgement_error: str = field(default="", init=False)

    def run_once(self) -> AgentResult | None:
        if self.wake_detector is not None:
            return self._run_local_wake_once()
        if self.wake_matcher is not None:
            return self._run_wake_once()
        self.wake_state = "recording"
        self._begin_foreground_turn()
        try:
            recording = self.recorder.record(self.stop_event)
            if recording is None:
                return None
            transcript = self._transcribe(recording)
            return self._handle_transcript(transcript, recording)
        finally:
            self._end_foreground_turn()
            if not self.stop_event.is_set():
                self.wake_state = "waiting"

    def _run_local_wake_once(self) -> AgentResult | None:
        self.wake_state = "waiting"
        foreground_started = False
        try:
            detector = self.wake_detector
            detection = detector.wait_for_wake(self.stop_event) if detector else None
            if detection is None:
                return None
            now = time.time()
            if self.last_wake_at is not None and now - self.last_wake_at < self.wake_cooldown_seconds:
                self.wake_state = "cooldown"
                return None
            self.last_wake_at = now
            self.last_wake_word = detection.keyword
            self.wake_count += 1
            self._begin_foreground_turn()
            foreground_started = True
            self.wake_state = "recording"
            self._speak_fixed_prompt(self.wake_acknowledgement)
            request_recording = self.recorder.record(self.stop_event)
            if request_recording is None:
                self._handle_silent_request()
                return None
            transcript = self._transcribe(request_recording)
            return self._handle_transcript(transcript, request_recording)
        finally:
            if foreground_started:
                self._end_foreground_turn()
            if not self.stop_event.is_set():
                self.wake_state = "waiting"

    def _run_wake_once(self) -> AgentResult | None:
        self.wake_state = "waiting"
        foreground_started = False
        try:
            wake_recording = self.recorder.record(self.stop_event)
            if wake_recording is None:
                return None
            wake_transcript = self._transcribe(wake_recording, expose_transcript=False)
            match = self.wake_matcher.match(wake_transcript) if self.wake_matcher else None
            if match is None or not match.triggered:
                return None

            now = time.time()
            if self.last_wake_at is not None and now - self.last_wake_at < self.wake_cooldown_seconds:
                self.wake_state = "cooldown"
                return None
            self.last_wake_at = now
            self.last_wake_word = match.keyword
            self.wake_count += 1
            self._begin_foreground_turn()
            foreground_started = True
            self.wake_state = "recording"

            if match.command:
                return self._handle_transcript(match.command, wake_recording)

            self._speak_fixed_prompt(self.wake_acknowledgement)
            request_recording = self.recorder.record(self.stop_event)
            if request_recording is None:
                self._handle_silent_request()
                return None
            transcript = self._transcribe(request_recording)
            return self._handle_transcript(transcript, request_recording)
        finally:
            if foreground_started:
                self._end_foreground_turn()
            if not self.stop_event.is_set():
                self.wake_state = "waiting"

    def _begin_foreground_turn(self) -> None:
        if self.foreground_turn_lock is not None:
            self.foreground_turn_lock.acquire()

    def _end_foreground_turn(self) -> None:
        if self.foreground_turn_lock is not None:
            self.foreground_turn_lock.release()

    def _transcribe(self, recording: RecordedAudio, expose_transcript: bool = True) -> str:
        self.last_recorded_at = time.time()
        self.wake_state = "working"
        started = time.perf_counter()
        try:
            transcript = self.recognizer.transcribe(
                recording.wav_bytes,
                recording.sample_rate,
            ).strip()
        finally:
            self.last_asr_latency_ms = round((time.perf_counter() - started) * 1000, 2)
        if expose_transcript:
            self.last_transcript = transcript
        return transcript

    def _handle_silent_request(self) -> None:
        if self.stop_event.is_set():
            return
        self.silence_timeout_count += 1
        self.last_silence_timeout_at = time.time()
        self.last_error = None
        self.wake_state = "answering"
        if self.silence_feedback_enabled:
            self._speak_fixed_prompt(self.silence_feedback)

    def _handle_transcript(self, transcript: str, recording: RecordedAudio) -> AgentResult | None:
        decision = self.transcript_filter.evaluate(transcript)
        self.last_transcript = decision.normalized if decision.accepted else ""
        if not decision.accepted:
            self.filtered_transcript_count += 1
            self.last_filter_reason = decision.reason
            self.last_filtered_at = time.time()
            self.last_error = None
            if self.wake_matcher is not None or self.wake_detector is not None:
                self.wake_state = "answering"
                self._speak_fixed_prompt(
                    "我刚才只听到一点杂音。请再叫一声小康，慢慢说一遍就好。"
                )
            return None

        self.wake_state = "working"
        safety = self.agent.safety.check(decision.normalized)
        acknowledgement_thread: threading.Thread | None = None
        if self.acknowledge_routine and not safety.is_emergency:
            acknowledgement_thread = self._start_routine_acknowledgement()
        agent_started = time.perf_counter()
        try:
            result = self.agent.run(AgentRequest(
                decision.normalized,
                user_id=self.user_id,
                session_id=self.session_id,
                source="voice",
                metadata={"defer_capability_wait": True},
            ))
        finally:
            self.last_agent_latency_ms = round(
                (time.perf_counter() - agent_started) * 1000,
                2,
            )
            if acknowledgement_thread is not None:
                acknowledgement_thread.join()
        self.session_id = result.session_id
        self.wake_state = "answering"
        answer_started = time.perf_counter()
        self.voice_output.speak(result.answer)
        self.last_answer_latency_ms = round(
            (time.perf_counter() - answer_started) * 1000,
            2,
        )
        self.last_turn_at = time.time()
        self.last_error = None
        if self.on_turn:
            self.on_turn({
                "transcript": decision.normalized,
                "answer": result.answer,
                "intent": result.intent.value,
                "risk_level": result.risk_level.value,
                "session_id": result.session_id,
                "recording_seconds": round(recording.duration_seconds, 3),
                "peak_rms": recording.peak_rms,
                "asr_latency_ms": self.last_asr_latency_ms,
                "agent_latency_ms": self.last_agent_latency_ms,
                "answer_latency_ms": self.last_answer_latency_ms,
            })
        return result

    def _speak_fixed_prompt(self, text: str) -> None:
        cached = getattr(self.voice_output, "speak_cached", None)
        if callable(cached):
            cached(text)
            return
        self.voice_output.speak(text)

    def _start_routine_acknowledgement(self) -> threading.Thread:
        self.last_acknowledgement_error = ""

        def deliver() -> None:
            try:
                self._speak_fixed_prompt(self.routine_acknowledgement)
            except Exception as exc:
                self.last_acknowledgement_error = f"{type(exc).__name__}: {exc}"

        thread = threading.Thread(
            target=deliver,
            name="smartcare-voice-acknowledgement",
            daemon=True,
        )
        thread.start()
        return thread

    def wake_status(self) -> dict[str, Any]:
        detector = self.wake_detector
        matcher = self.wake_matcher
        enabled = detector is not None or matcher is not None
        if detector is not None:
            words = list(detector.keywords)
            backend = detector.backend
        elif matcher is not None:
            words = list(matcher.keywords)
            backend = "speech_recognition_gate"
        else:
            words = []
            backend = "disabled"
        stage = self._public_voice_stage()
        return {
            "enabled": enabled,
            "state": stage,
            "state_label": {
                "waiting": "待唤醒",
                "recording": "录音中",
                "working": "工作中",
                "answering": "回答中",
            }[stage],
            "words": words,
            "detected": self.last_wake_at is not None,
            "last_wake_at": self.last_wake_at,
            "last_wake_word": self.last_wake_word,
            "count": self.wake_count,
            "backend": backend,
            "local": detector is not None,
            "fallback_reason": self.wake_backend_fallback_reason,
        }

    def _public_voice_stage(self) -> str:
        if self.wake_state in {"recording", "working", "answering"}:
            return self.wake_state
        return "waiting"

    def close(self) -> None:
        detector = self.wake_detector
        if detector is not None:
            detector.close()

    @staticmethod
    def _valid_transcript(text: str) -> bool:
        return VoiceTranscriptFilter().evaluate(text).accepted

    def filter_status(self) -> dict[str, Any]:
        return {
            "enabled": self.transcript_filter.enabled,
            "filtered_count": self.filtered_transcript_count,
            "last_reason": self.last_filter_reason,
            "last_filtered_at": self.last_filtered_at,
            "silence_timeout_count": self.silence_timeout_count,
            "last_silence_timeout_at": self.last_silence_timeout_at,
        }

    def timing_status(self) -> dict[str, Any]:
        output = self.voice_output
        return {
            "asr_ms": self.last_asr_latency_ms,
            "agent_ms": self.last_agent_latency_ms,
            "answer_total_ms": self.last_answer_latency_ms,
            "tts_synthesis_ms": getattr(output, "last_synthesis_ms", None),
            "playback_ms": getattr(output, "last_playback_ms", None),
            "playback_started_at": getattr(output, "last_playback_started_at", None),
            "acknowledgement_error": self.last_acknowledgement_error,
        }


class BoardVoiceService:
    def __init__(self, runtime: BoardVoiceRuntime):
        self.runtime = runtime
        self._thread: threading.Thread | None = None
        self._state_lock = threading.RLock()
        self._running = False

    def start(self) -> None:
        with self._state_lock:
            if self._thread and self._thread.is_alive():
                return
            self.runtime.stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="smartcare-board-voice",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self.runtime.stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=3.0)

    def _run(self) -> None:
        self._running = True
        try:
            while not self.runtime.stop_event.is_set():
                try:
                    self.runtime.run_once()
                except (AudioDeviceError, SpeechServiceError) as exc:
                    self.runtime.last_error = f"{type(exc).__name__}: {exc}"
                    logger.error("板卡语音轮次失败：%s", exc)
                    self.runtime.stop_event.wait(1.0)
                except Exception as exc:
                    self.runtime.last_error = f"{type(exc).__name__}: {exc}"
                    logger.exception("板卡语音轮次出现未预期异常")
                    self.runtime.stop_event.wait(1.0)
        finally:
            self._running = False
            self.runtime.close()

    def status(self) -> dict[str, Any]:
        output = self.runtime.voice_output
        return {
            "enabled": True,
            "running": self._running,
            "input_verified": self.runtime.last_recorded_at is not None,
            "output_verified": bool(getattr(output, "verified", False)),
            "last_recorded_at": self.runtime.last_recorded_at,
            "last_spoken_at": getattr(output, "last_spoken_at", None),
            "last_turn_at": self.runtime.last_turn_at,
            "last_transcript": self.runtime.last_transcript,
            "error": self.runtime.last_error or getattr(output, "last_error", None),
            "wake": self.runtime.wake_status(),
            "filter": self.runtime.filter_status(),
            "vad": self.runtime.recorder.vad_status(),
            "timing": self.runtime.timing_status(),
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SmartCare BM1684板卡语音运行服务")
    parser.add_argument("--db", default="data/smartcare_voice.db", help="SQLite数据库路径")
    parser.add_argument("--user", default="default", help="语音交互用户ID")
    parser.add_argument("--once", action="store_true", help="完成一轮有效语音后退出")
    parser.add_argument("--probe", action="store_true", help="只检查板卡录音和播放设备")
    parser.add_argument("--speaker-test", action="store_true", help="只播放一次本地测试音")
    parser.add_argument("--wake", action="store_true", help="显式启用唤醒词门控")
    parser.add_argument("--no-wake", action="store_true", help="关闭唤醒词，直接监听每轮请求")
    parser.add_argument("--json", action="store_true", help="以JSON输出设备或轮次状态")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.probe:
        report = probe_board_audio()
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _plain_probe(report))
        return 0 if all(bool(item.get("available")) for item in report.values()) else 1

    settings = load_settings(Path(args.db))
    if args.speaker_test:
        BoardAudioPlayer(
            playback_device=settings.audio_playback_device,
            backend=settings.audio_playback_backend,
        ).test_tone()
        print("测试音已经提交给板卡播放器；是否真实听到声音需由现场确认。")
        return 0

    stack = create_board_speech_stack(settings)
    wake_selection = configure_voice_wake(
        settings,
        stack,
        enabled=(settings.voice_wake_enabled or args.wake) and not args.no_wake,
    )
    foreground_turn_lock = threading.RLock()
    notification_voice_output = ForegroundAwareNotificationVoiceOutput(
        stack.voice_output,
        foreground_turn_lock,
    )
    agent = create_default_agent(args.db, voice_output=notification_voice_output)
    runtime = BoardVoiceRuntime(
        agent,
        stack.recorder,
        stack.recognizer,
        stack.voice_output,
        foreground_turn_lock=foreground_turn_lock,
        user_id=args.user,
        acknowledge_routine=settings.voice_acknowledgement,
        wake_matcher=wake_selection.matcher,
        wake_detector=wake_selection.detector,
        wake_backend_fallback_reason=wake_selection.fallback_reason,
        wake_cooldown_seconds=settings.voice_wake_cooldown_seconds,
        silence_feedback_enabled=settings.voice_silence_feedback,
        transcript_filter=VoiceTranscriptFilter(
            enabled=settings.voice_transcript_filter_enabled
        ),
    )
    try:
        if runtime.wake_detector is not None or runtime.wake_matcher is not None:
            wake = runtime.wake_status()
            words = "、".join(wake["words"])
            backend = "讯飞本地MSC" if wake["local"] else "百度ASR文字门控（降级）"
            print(
                f"SmartCare板卡语音已启动。请先说唤醒词“{words}”；"
                f"当前后端：{backend}。Ctrl+C退出。"
            )
            if wake["fallback_reason"]:
                print(f"讯飞本地唤醒不可用，已降级：{wake['fallback_reason']}")
        else:
            print("SmartCare板卡语音已启动。请直接对麦克风说话，Ctrl+C退出。")
        while True:
            result = runtime.run_once()
            if result is not None:
                print(f"您：{runtime.last_transcript}")
                print(f"SmartCare：{result.answer}")
                if args.once:
                    return 0 if result.status == "completed" else 1
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        runtime.stop_event.set()
        agent.close()


def _plain_probe(report: dict[str, object]) -> str:
    lines: list[str] = []
    for name in ("capture", "playback"):
        item = dict(report.get(name) or {})
        lines.append(f"{name}: {'可用' if item.get('available') else '不可用'}")
        lines.append(str(item.get("detail") or ""))
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
