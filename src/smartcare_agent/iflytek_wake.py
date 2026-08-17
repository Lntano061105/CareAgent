from __future__ import annotations

import ctypes
import json
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .board_audio import AudioDeviceError


MSC_AUDIO_SAMPLE_FIRST = 1
MSC_AUDIO_SAMPLE_CONTINUE = 2
MSC_AUDIO_SAMPLE_LAST = 4
MSC_IVW_MSG_WAKEUP = 1
MSC_IVW_MSG_ERROR = 2


class WakeDetectorError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class WakeDetection:
    keyword: str


class VoiceWakeDetector(Protocol):
    backend: str
    keywords: tuple[str, ...]

    def wait_for_wake(self, stop_event: threading.Event) -> WakeDetection | None: ...

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def close(self) -> None: ...


@dataclass(slots=True)
class IflytekMscEngine:
    """Thin, local-only adapter over the iFLYTEK MSC wake-word ABI."""

    app_id: str
    library_path: Path
    resource_path: Path
    threshold: str = "0:1600"
    dll_loader: Callable[[str], Any] = field(default=ctypes.CDLL, repr=False)
    _dll: Any | None = field(default=None, init=False, repr=False)
    _session_id: bytes | None = field(default=None, init=False, repr=False)
    _callback: Any | None = field(default=None, init=False, repr=False)
    _callback_type: Any | None = field(default=None, init=False, repr=False)
    _wake_event: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _detected_keyword: str = field(default="", init=False, repr=False)
    _callback_error: str = field(default="", init=False, repr=False)

    def open(self) -> None:
        if self._dll is not None:
            return
        if not self.app_id.strip():
            raise WakeDetectorError("缺少SMARTCARE_IFLYTEK_APP_ID")
        library = self.library_path.expanduser().resolve()
        resource = self.resource_path.expanduser().resolve()
        if not library.is_file():
            raise WakeDetectorError(f"讯飞MSC动态库不存在：{library}")
        if not resource.is_file():
            raise WakeDetectorError(f"讯飞唤醒资源不存在：{resource}")
        try:
            dll = self.dll_loader(str(library))
        except OSError as exc:
            raise WakeDetectorError(f"讯飞MSC动态库加载失败：{exc}") from exc
        self._configure_abi(dll)
        callback_type = ctypes.CFUNCTYPE(
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        callback = callback_type(self._on_notify)
        work_dir = str(library.parent)
        login_params = (
            f"appid={self.app_id.strip()},work_dir={work_dir},"
            "native_engine_log_level=0,engine_log_level=0"
        ).encode("utf-8")
        result = int(dll.MSPLogin(None, None, login_params))
        if result != 0:
            raise WakeDetectorError(f"讯飞MSC登录失败，错误码：{result}")
        self.library_path = library
        self.resource_path = resource
        self._callback_type = callback_type
        self._callback = callback
        self._dll = dll

    def begin(self) -> None:
        self.open()
        if self._session_id is not None:
            raise WakeDetectorError("讯飞唤醒会话已经启动")
        self._wake_event.clear()
        self._detected_keyword = ""
        self._callback_error = ""
        error_code = ctypes.c_int()
        params = (
            f"sst=wakeup,ivw_threshold={self.threshold},"
            f"ivw_res_path=fo|{self.resource_path}"
        ).encode("utf-8")
        session_id = self._dll.QIVWSessionBegin(None, params, ctypes.byref(error_code))
        if error_code.value != 0 or not session_id:
            raise WakeDetectorError(
                f"讯飞唤醒会话创建失败，错误码：{error_code.value}"
            )
        self._session_id = bytes(session_id)
        result = int(self._dll.QIVWRegisterNotify(
            self._session_id,
            self._callback,
            None,
        ))
        if result != 0:
            self.end("register notify failed")
            raise WakeDetectorError(f"讯飞唤醒回调注册失败，错误码：{result}")

    def write(self, pcm: bytes, status: int) -> None:
        if self._session_id is None:
            raise WakeDetectorError("讯飞唤醒会话尚未启动")
        if not pcm:
            return
        buffer = ctypes.create_string_buffer(pcm)
        result = int(self._dll.QIVWAudioWrite(
            self._session_id,
            ctypes.cast(buffer, ctypes.c_void_p),
            len(pcm),
            int(status),
        ))
        if result != 0:
            raise WakeDetectorError(f"讯飞唤醒音频写入失败，错误码：{result}")
        self.raise_for_callback_error()

    def finish_audio(self) -> None:
        if self._session_id is None:
            return
        result = int(self._dll.QIVWAudioWrite(
            self._session_id,
            None,
            0,
            MSC_AUDIO_SAMPLE_LAST,
        ))
        if result != 0:
            raise WakeDetectorError(f"讯飞唤醒音频结束失败，错误码：{result}")

    def take_detection(self, default_keyword: str) -> WakeDetection | None:
        self.raise_for_callback_error()
        if not self._wake_event.is_set():
            return None
        return WakeDetection(self._detected_keyword or default_keyword)

    def raise_for_callback_error(self) -> None:
        if self._callback_error:
            raise WakeDetectorError(self._callback_error)

    def end(self, reason: str = "normal") -> None:
        session_id = self._session_id
        self._session_id = None
        if self._dll is not None and session_id is not None:
            self._dll.QIVWSessionEnd(session_id, reason.encode("utf-8"))

    def close(self) -> None:
        self.end()
        dll = self._dll
        self._dll = None
        if dll is not None:
            dll.MSPLogout()

    def _on_notify(
        self,
        session_id: bytes | None,
        message: int,
        param1: int,
        param2: int,
        info: int | None,
        user_data: int | None,
    ) -> int:
        del session_id, user_data
        if message == MSC_IVW_MSG_WAKEUP:
            self._detected_keyword = self._parse_keyword(info)
            self._wake_event.set()
        elif message == MSC_IVW_MSG_ERROR:
            self._callback_error = f"讯飞唤醒回调错误：{param1}/{param2}"
        return 0

    @staticmethod
    def _parse_keyword(info: int | None) -> str:
        if not info:
            return ""
        try:
            raw = ctypes.string_at(info).decode("utf-8", errors="replace")
            payload = json.loads(raw)
            results = payload.get("rlt") if isinstance(payload, dict) else None
            if isinstance(results, list) and results and isinstance(results[0], dict):
                return str(results[0].get("keyword") or "").strip()
        except (TypeError, ValueError, json.JSONDecodeError):
            return ""
        return ""

    @staticmethod
    def _configure_abi(dll: Any) -> None:
        dll.MSPLogin.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
        dll.MSPLogin.restype = ctypes.c_int
        dll.MSPLogout.argtypes = []
        dll.MSPLogout.restype = ctypes.c_int
        dll.QIVWSessionBegin.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        dll.QIVWSessionBegin.restype = ctypes.c_char_p
        dll.QIVWRegisterNotify.restype = ctypes.c_int
        dll.QIVWAudioWrite.argtypes = [
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_int,
        ]
        dll.QIVWAudioWrite.restype = ctypes.c_int
        dll.QIVWSessionEnd.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        dll.QIVWSessionEnd.restype = ctypes.c_int


@dataclass(slots=True)
class IflytekWakeDetector:
    """Headless-board wake detector using arecord plus the local MSC engine."""

    engine: IflytekMscEngine
    keyword: str = "小康"
    capture_device: str = ""
    sample_rate: int = 16000
    chunk_frames: int = 1024
    executable: str = "arecord"
    popen_factory: Callable[..., Any] = field(default=subprocess.Popen, repr=False)
    executable_resolver: Callable[[str], str | None] = field(default=shutil.which, repr=False)
    audio_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    backend: str = field(default="iflytek_msc_local", init=False)
    _paused: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _closed: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _process_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _active_process: Any | None = field(default=None, init=False, repr=False)

    @property
    def keywords(self) -> tuple[str, ...]:
        return (self.keyword,)

    def startup_check(self) -> None:
        if self.executable_resolver(self.executable) is None:
            raise AudioDeviceError(f"找不到板卡录音命令：{self.executable}")
        self.engine.open()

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

    def wait_for_wake(self, stop_event: threading.Event) -> WakeDetection | None:
        self.startup_check()
        chunk_bytes = self.chunk_frames * 2
        while not stop_event.is_set() and not self._closed.is_set():
            if self._paused.is_set():
                stop_event.wait(0.05)
                continue
            self.engine.begin()
            process = None
            wrote_audio = False
            try:
                with self.audio_lock:
                    if self._paused.is_set() or stop_event.is_set() or self._closed.is_set():
                        continue
                    process = self.popen_factory(
                        self.command(),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                    if process.stdout is None:
                        raise AudioDeviceError("讯飞唤醒录音进程没有提供音频流")
                    with self._process_lock:
                        self._active_process = process
                    first = True
                    while not stop_event.is_set() and not self._closed.is_set():
                        if self._paused.is_set():
                            break
                        chunk = process.stdout.read(chunk_bytes)
                        if not chunk:
                            if self._paused.is_set() or stop_event.is_set() or self._closed.is_set():
                                break
                            if process.poll() is not None:
                                raise AudioDeviceError(self._process_error(process))
                            continue
                        self.engine.write(
                            chunk,
                            MSC_AUDIO_SAMPLE_FIRST if first else MSC_AUDIO_SAMPLE_CONTINUE,
                        )
                        first = False
                        wrote_audio = True
                        detection = self.engine.take_detection(self.keyword)
                        if detection is not None:
                            return detection
            finally:
                with self._process_lock:
                    self._active_process = None
                if process is not None:
                    self._stop_process(process)
                try:
                    if wrote_audio:
                        self.engine.finish_audio()
                finally:
                    self.engine.end()
        return None

    def pause(self) -> None:
        self._paused.set()
        with self._process_lock:
            process = self._active_process
        if process is not None:
            self._stop_process(process)

    def resume(self) -> None:
        if not self._closed.is_set():
            self._paused.clear()

    def close(self) -> None:
        self._closed.set()
        self.pause()
        self.engine.close()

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
        message = ""
        if process.stderr is not None:
            try:
                message = process.stderr.read(2048).decode("utf-8", errors="replace").strip()
            except Exception:
                message = ""
        return f"讯飞唤醒录音设备不可用：{message or '录音进程提前退出'}"
