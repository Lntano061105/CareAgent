from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable


BAIDU_TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
BAIDU_ASR_URL = "https://vop.baidubce.com/pro_api"
BAIDU_TTS_URL = "https://tsn.baidu.com/text2audio"


class SpeechServiceError(RuntimeError):
    pass


def _read_json(response: Any) -> dict[str, Any]:
    payload = response.read()
    parsed = json.loads(payload.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise SpeechServiceError("语音服务返回格式无效")
    return parsed


@dataclass(slots=True)
class BaiduTokenProvider:
    api_key: str
    secret_key: str
    timeout_seconds: float = 8.0
    urlopen: Callable[..., Any] = field(default=urllib.request.urlopen, repr=False)
    _token: str = field(default="", init=False, repr=False)
    _expires_at: float = field(default=0.0, init=False, repr=False)

    def get(self) -> str:
        if not self.api_key or not self.secret_key:
            raise SpeechServiceError("SmartCare 尚未配置百度语音服务凭证")
        now = time.time()
        if self._token and now < self._expires_at:
            return self._token
        query = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": self.api_key,
            "client_secret": self.secret_key,
        })
        request = urllib.request.Request(f"{BAIDU_TOKEN_URL}?{query}", method="POST")
        try:
            with self.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = _read_json(response)
        except urllib.error.HTTPError as exc:
            raise SpeechServiceError(f"百度语音鉴权失败（HTTP {exc.code}）") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SpeechServiceError("百度语音鉴权连接失败") from exc
        token = str(payload.get("access_token") or "")
        if not token:
            raise SpeechServiceError("百度语音鉴权没有返回有效令牌")
        expires_in = max(600, int(payload.get("expires_in") or 2592000))
        self._token = token
        self._expires_at = now + expires_in - 300
        return token


@dataclass(slots=True)
class BaiduSpeechRecognizer:
    tokens: BaiduTokenProvider
    timeout_seconds: float = 15.0
    device_id: str = "smartcare-board"
    dev_pid: int = 80001
    urlopen: Callable[..., Any] = field(default=urllib.request.urlopen, repr=False)

    def transcribe(self, audio: bytes, sample_rate: int) -> str:
        if not audio:
            raise SpeechServiceError("没有可供识别的录音")
        if sample_rate != 16000:
            raise SpeechServiceError("百度语音识别当前只接收16kHz录音")
        payload = json.dumps({
            "format": "wav",
            "rate": sample_rate,
            "channel": 1,
            "cuid": self.device_id,
            "dev_pid": self.dev_pid,
            "speech": base64.b64encode(audio).decode("ascii"),
            "len": len(audio),
            "token": self.tokens.get(),
        }, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            BAIDU_ASR_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.urlopen(request, timeout=self.timeout_seconds) as response:
                result = _read_json(response)
        except urllib.error.HTTPError as exc:
            raise SpeechServiceError(f"百度语音识别失败（HTTP {exc.code}）") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SpeechServiceError("百度语音识别连接失败") from exc
        candidates = result.get("result")
        if isinstance(candidates, list) and candidates:
            return str(candidates[0]).strip()
        code = result.get("err_no")
        raise SpeechServiceError(f"百度语音识别没有得到有效文本（错误码 {code}）")


@dataclass(slots=True)
class BaiduSpeechSynthesizer:
    tokens: BaiduTokenProvider
    timeout_seconds: float = 15.0
    device_id: str = "smartcare-board"
    speed: int = 5
    pitch: int = 5
    volume: int = 10
    voice_person: int = 5
    urlopen: Callable[..., Any] = field(default=urllib.request.urlopen, repr=False)

    def synthesize(self, text: str) -> bytes:
        clean_text = str(text or "").strip()
        if not clean_text:
            raise SpeechServiceError("待合成的回复为空")
        form = urllib.parse.urlencode({
            "tex": clean_text,
            "tok": self.tokens.get(),
            "cuid": self.device_id,
            "ctp": 1,
            "lan": "zh",
            "spd": self.speed,
            "pit": self.pitch,
            "vol": self.volume,
            "per": self.voice_person,
            "aue": 6,
        }).encode("utf-8")
        request = urllib.request.Request(
            BAIDU_TTS_URL,
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with self.urlopen(request, timeout=self.timeout_seconds) as response:
                content_type = str(response.headers.get("Content-Type") or "").lower()
                audio = response.read()
        except urllib.error.HTTPError as exc:
            raise SpeechServiceError(f"百度语音合成失败（HTTP {exc.code}）") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SpeechServiceError("百度语音合成连接失败") from exc
        if "audio" not in content_type or not audio:
            raise SpeechServiceError("百度语音合成没有返回WAV音频")
        return audio
