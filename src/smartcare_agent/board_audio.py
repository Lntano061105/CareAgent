from __future__ import annotations

import io
import math
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from array import array
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .voice_activity import (
    VoiceActivityDetector,
    create_voice_activity_detector,
    pcm16_rms,
)


class AudioDeviceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RecordedAudio:
    wav_bytes: bytes
    sample_rate: int
    duration_seconds: float
    peak_rms: int


def _pcm16_rms(data: bytes) -> int:
    return pcm16_rms(data)


def _wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm)
    return output.getvalue()


@dataclass(slots=True)
class AlsaTurnRecorder:
    """Board-side mono recorder with pluggable local voice activity detection."""

    capture_device: str = ""
    sample_rate: int = 16000
    # 20 ms at 16 kHz, which is a frame size accepted by WebRTC VAD.
    chunk_frames: int = 320
    energy_threshold: int = 800
    vad_backend: str = "auto"
    vad_aggressiveness: int = 2
    vad_noise_multiplier: float = 2.8
    max_wait_seconds: float = 10.0
    silence_seconds: float = 1.0
    min_speech_seconds: float = 0.25
    max_record_seconds: float = 20.0
    pre_roll_seconds: float = 0.35
    executable: str = "arecord"
    popen_factory: Callable[..., Any] = field(default=subprocess.Popen, repr=False)
    audio_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    voice_activity_detector: VoiceActivityDetector | None = field(default=None, repr=False)
    vad_fallback_reason: str = field(default="", init=False)

    def __post_init__(self) -> None:
        if self.voice_activity_detector is None:
            detector, reason = create_voice_activity_detector(
                self.vad_backend,
                energy_threshold=self.energy_threshold,
                aggressiveness=self.vad_aggressiveness,
                noise_multiplier=self.vad_noise_multiplier,
            )
            self.voice_activity_detector = detector
            self.vad_fallback_reason = reason

    def command(self) -> list[str]:
        command = [self.executable, "-q"]
        if self.capture_device:
            command.extend(["-D", self.capture_device])
        command.extend([
            "-t", "raw",
            "-f", "S16_LE",
            "-c", "1",
            "-r", str(self.sample_rate),
        ])
        return command

    def record(self, stop_event: threading.Event | None = None) -> RecordedAudio | None:
        if shutil.which(self.executable) is None:
            raise AudioDeviceError(f"找不到板卡录音命令：{self.executable}")
        stop_event = stop_event or threading.Event()
        chunk_bytes = self.chunk_frames * 2
        chunks_per_second = self.sample_rate / self.chunk_frames
        pre_roll_count = max(1, round(self.pre_roll_seconds * chunks_per_second))
        max_wait_chunks = max(1, round(self.max_wait_seconds * chunks_per_second))
        silence_limit = max(1, round(self.silence_seconds * chunks_per_second))
        min_speech_chunks = max(1, round(self.min_speech_seconds * chunks_per_second))
        max_record_chunks = max(1, round(self.max_record_seconds * chunks_per_second))
        detector = self.voice_activity_detector
        if detector is None:
            raise AudioDeviceError("本地语音活动检测器没有初始化")
        detector.reset()

        with self.audio_lock:
            process = self.popen_factory(
                self.command(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if process.stdout is None:
                self._stop_process(process)
                raise AudioDeviceError("录音进程没有提供音频数据流")
            pending: deque[bytes] = deque(maxlen=pre_roll_count)
            frames: list[bytes] = []
            started = False
            waited = 0
            recorded = 0
            active_chunks = 0
            silent_chunks = 0
            peak_rms = 0
            try:
                while not stop_event.is_set():
                    chunk = process.stdout.read(chunk_bytes)
                    if not chunk:
                        if process.poll() is not None:
                            error = self._process_error(process)
                            raise AudioDeviceError(error or "录音设备没有返回音频数据")
                        continue
                    level = _pcm16_rms(chunk)
                    peak_rms = max(peak_rms, level)
                    voiced = detector.is_speech(chunk, self.sample_rate, level)
                    if not started:
                        pending.append(chunk)
                        waited += 1
                        if voiced:
                            started = True
                            frames.extend(pending)
                            active_chunks = 1
                        elif waited >= max_wait_chunks:
                            return None
                        continue

                    frames.append(chunk)
                    recorded += 1
                    if voiced:
                        active_chunks += 1
                        silent_chunks = 0
                    else:
                        silent_chunks += 1
                    if recorded >= max_record_chunks:
                        break
                    if active_chunks >= min_speech_chunks and silent_chunks >= silence_limit:
                        break
            finally:
                self._stop_process(process)

        if not started or active_chunks < min_speech_chunks:
            return None
        pcm = b"".join(frames)
        duration = len(pcm) / 2 / self.sample_rate
        return RecordedAudio(
            wav_bytes=_wav_bytes(pcm, self.sample_rate),
            sample_rate=self.sample_rate,
            duration_seconds=duration,
            peak_rms=peak_rms,
        )

    def vad_status(self) -> dict[str, Any]:
        detector = self.voice_activity_detector
        status = detector.status() if detector is not None else {"backend": "unavailable"}
        return {
            "requested_backend": self.vad_backend,
            **status,
            "fallback_reason": self.vad_fallback_reason,
        }

    @staticmethod
    def _stop_process(process: Any) -> None:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1.0)
            except Exception:
                process.kill()
                process.wait(timeout=1.0)

    @staticmethod
    def _process_error(process: Any) -> str:
        if process.stderr is None:
            return ""
        try:
            message = process.stderr.read(2048).decode("utf-8", errors="replace").strip()
        except Exception:
            return ""
        return f"录音设备不可用：{message}" if message else ""


@dataclass(slots=True)
class BoardAudioPlayer:
    """Fixed-command WAV player for ALSA/PulseAudio on headless boards."""

    playback_device: str = ""
    backend: str = "auto"
    timeout_seconds: float = 60.0
    run_command: Callable[..., Any] = field(default=subprocess.run, repr=False)
    audio_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def selected_backend(self) -> str:
        requested = self.backend.strip().lower() or "auto"
        if requested not in {"auto", "aplay", "paplay"}:
            raise AudioDeviceError("播放后端只能是 auto、aplay 或 paplay")
        if requested in {"auto", "aplay"} and shutil.which("aplay"):
            return "aplay"
        if requested in {"auto", "paplay"} and shutil.which("paplay"):
            return "paplay"
        raise AudioDeviceError("板卡上没有可用的 aplay 或 paplay 播放命令")

    def command(self, backend: str | None = None, file_path: str | None = None) -> list[str]:
        selected = backend or self.selected_backend()
        if selected == "aplay":
            command = ["aplay", "-q"]
            if self.playback_device:
                command.extend(["-D", self.playback_device])
            if file_path:
                command.append(file_path)
            return command
        command = ["paplay"]
        if self.playback_device:
            command.extend(["--device", self.playback_device])
        if file_path:
            command.append(file_path)
        return command

    def play(self, wav_audio: bytes) -> None:
        if not wav_audio:
            raise AudioDeviceError("待播放的语音为空")
        backend = self.selected_backend()
        with self.audio_lock:
            if backend == "aplay":
                completed = self.run_command(
                    self.command(backend),
                    input=wav_audio,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=self.timeout_seconds,
                    check=False,
                )
            else:
                with tempfile.NamedTemporaryFile(suffix=".wav") as audio_file:
                    audio_file.write(wav_audio)
                    audio_file.flush()
                    completed = self.run_command(
                        self.command(backend, audio_file.name),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        timeout=self.timeout_seconds,
                        check=False,
                    )
            if int(completed.returncode) != 0:
                error = bytes(completed.stderr or b"").decode("utf-8", errors="replace").strip()
                raise AudioDeviceError(f"扬声器播放失败：{error or '播放器返回非零状态'}")

    def test_tone(self, duration_seconds: float = 0.35, frequency_hz: float = 523.25) -> None:
        sample_rate = 16000
        frame_count = max(1, int(sample_rate * duration_seconds))
        samples = array("h")
        for index in range(frame_count):
            edge = min(index / 400, (frame_count - index) / 400, 1.0)
            value = int(8000 * max(0.0, edge) * math.sin(2 * math.pi * frequency_hz * index / sample_rate))
            samples.append(value)
        self.play(_wav_bytes(samples.tobytes(), sample_rate))


def probe_board_audio() -> dict[str, object]:
    result: dict[str, object] = {}
    for kind, command in (("capture", ["arecord", "-l"]), ("playback", ["aplay", "-l"])):
        executable = shutil.which(command[0])
        if not executable:
            result[kind] = {"available": False, "detail": f"缺少 {command[0]}"}
            continue
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=5,
            check=False,
        )
        detail = completed.stdout.decode("utf-8", errors="replace").strip()
        result[kind] = {
            "available": completed.returncode == 0,
            "detail": detail,
        }
    return result
