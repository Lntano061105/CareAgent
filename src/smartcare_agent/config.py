from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_env_file(path: str | Path | None = None) -> Path | None:
    """Load a simple local .env without overriding process environment values."""
    candidates = [Path(path)] if path else [PROJECT_ROOT / ".env", Path.cwd() / ".env"]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        for raw_line in candidate.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
        return candidate
    return None


load_env_file()


def _first_env(*names: str, default: str = "") -> str:
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value is not None and value.strip() else default


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value is not None and value.strip() else default


@dataclass(frozen=True, slots=True)
class Settings:
    database_path: Path = Path(os.getenv("SMARTCARE_DB", "data/smartcare.db"))
    max_agent_turns: int = int(os.getenv("SMARTCARE_MAX_TURNS", "6"))
    max_tool_calls: int = int(os.getenv("SMARTCARE_MAX_TOOL_CALLS", "5"))
    care_cooldown_hours: float = float(os.getenv("SMARTCARE_CARE_COOLDOWN_HOURS", "12"))
    evolution_min_episodes: int = int(os.getenv("SMARTCARE_EVOLUTION_MIN_EPISODES", "3"))
    evolution_min_support: float = float(os.getenv("SMARTCARE_EVOLUTION_MIN_SUPPORT", "0.6"))
    model_api_base: str = _first_env("SMARTCARE_MODEL_API_BASE", "LLM_BASE_URL")
    model_api_key: str = _first_env("SMARTCARE_MODEL_API_KEY", "LLM_API_KEY", "DASHSCOPE_API_KEY")
    model_name: str = _first_env("SMARTCARE_MODEL_NAME", "LLM_MODEL")
    skill_model_api_base: str = _first_env("SMARTCARE_SKILL_MODEL_API_BASE")
    skill_model_api_key: str = _first_env("SMARTCARE_SKILL_MODEL_API_KEY", "DEEPSEEK_API_KEY")
    skill_model_name: str = _first_env("SMARTCARE_SKILL_MODEL_NAME")
    tool_response_polish: bool = _env_bool("SMARTCARE_TOOL_RESPONSE_POLISH", True)
    demo_relaxed_skill_review: bool = _env_bool("SMARTCARE_DEMO_RELAXED_SKILL_REVIEW", False)
    speech_api_key: str = _first_env("SMARTCARE_BAIDU_SPEECH_API_KEY", "BAIDU_API_KEY")
    speech_secret_key: str = _first_env("SMARTCARE_BAIDU_SPEECH_SECRET_KEY", "BAIDU_SECRET_KEY")
    audio_capture_device: str = _first_env("SMARTCARE_AUDIO_CAPTURE_DEVICE")
    audio_playback_device: str = _first_env("SMARTCARE_AUDIO_PLAYBACK_DEVICE")
    audio_playback_backend: str = _first_env(
        "SMARTCARE_AUDIO_PLAYBACK_BACKEND", default="auto"
    )
    audio_energy_threshold: int = _env_int("SMARTCARE_AUDIO_ENERGY_THRESHOLD", 800)
    audio_vad_backend: str = _first_env("SMARTCARE_AUDIO_VAD_BACKEND", default="auto")
    audio_vad_aggressiveness: int = _env_int("SMARTCARE_AUDIO_VAD_AGGRESSIVENESS", 2)
    audio_vad_noise_multiplier: float = _env_float(
        "SMARTCARE_AUDIO_VAD_NOISE_MULTIPLIER", 2.8
    )
    audio_max_wait_seconds: float = _env_float("SMARTCARE_AUDIO_MAX_WAIT_SECONDS", 10.0)
    audio_silence_seconds: float = _env_float("SMARTCARE_AUDIO_SILENCE_SECONDS", 1.0)
    audio_max_record_seconds: float = _env_float("SMARTCARE_AUDIO_MAX_RECORD_SECONDS", 20.0)
    voice_acknowledgement: bool = _env_bool("SMARTCARE_VOICE_ACKNOWLEDGEMENT", True)
    voice_silence_feedback: bool = _env_bool("SMARTCARE_VOICE_SILENCE_FEEDBACK", True)
    voice_wake_enabled: bool = _env_bool("SMARTCARE_VOICE_WAKE_ENABLED", False)
    voice_wake_words: str = _first_env("SMARTCARE_VOICE_WAKE_WORDS", default="小康")
    voice_wake_cooldown_seconds: float = _env_float(
        "SMARTCARE_VOICE_WAKE_COOLDOWN_SECONDS", 2.0
    )
    voice_wake_backend: str = _first_env(
        "SMARTCARE_VOICE_WAKE_BACKEND", default="iflytek"
    )
    voice_wake_fallback_to_transcript: bool = _env_bool(
        "SMARTCARE_VOICE_WAKE_FALLBACK_TO_TRANSCRIPT", True
    )
    iflytek_app_id: str = _first_env("SMARTCARE_IFLYTEK_APP_ID", "IFLYTEK_APP_ID")
    iflytek_msc_library: str = _first_env(
        "SMARTCARE_IFLYTEK_MSC_LIBRARY",
        default=str(PROJECT_ROOT / "vendor" / "iflytek_msc" / "libmsc.so"),
    )
    iflytek_wake_resource: str = _first_env(
        "SMARTCARE_IFLYTEK_WAKE_RESOURCE",
        default=str(
            PROJECT_ROOT
            / "vendor"
            / "iflytek_msc"
            / "res"
            / "ivw"
            / "wakeupresource.jet"
        ),
    )
    iflytek_wake_threshold: str = _first_env(
        "SMARTCARE_IFLYTEK_WAKE_THRESHOLD", default="0:1600"
    )
    voice_transcript_filter_enabled: bool = _env_bool(
        "SMARTCARE_VOICE_TRANSCRIPT_FILTER_ENABLED", True
    )
    weather_enabled: bool = _env_bool("SMARTCARE_WEATHER_ENABLED", True)
    weather_timeout_seconds: float = _env_float("SMARTCARE_WEATHER_TIMEOUT_SECONDS", 8.0)


def load_settings(database_path: str | Path | None = None) -> Settings:
    base = Settings()
    if database_path is None:
        return base
    return Settings(
        database_path=Path(database_path),
        max_agent_turns=base.max_agent_turns,
        max_tool_calls=base.max_tool_calls,
        care_cooldown_hours=base.care_cooldown_hours,
        evolution_min_episodes=base.evolution_min_episodes,
        evolution_min_support=base.evolution_min_support,
        model_api_base=base.model_api_base,
        model_api_key=base.model_api_key,
        model_name=base.model_name,
        skill_model_api_base=base.skill_model_api_base,
        skill_model_api_key=base.skill_model_api_key,
        skill_model_name=base.skill_model_name,
        tool_response_polish=base.tool_response_polish,
        demo_relaxed_skill_review=base.demo_relaxed_skill_review,
        speech_api_key=base.speech_api_key,
        speech_secret_key=base.speech_secret_key,
        audio_capture_device=base.audio_capture_device,
        audio_playback_device=base.audio_playback_device,
        audio_playback_backend=base.audio_playback_backend,
        audio_energy_threshold=base.audio_energy_threshold,
        audio_vad_backend=base.audio_vad_backend,
        audio_vad_aggressiveness=base.audio_vad_aggressiveness,
        audio_vad_noise_multiplier=base.audio_vad_noise_multiplier,
        audio_max_wait_seconds=base.audio_max_wait_seconds,
        audio_silence_seconds=base.audio_silence_seconds,
        audio_max_record_seconds=base.audio_max_record_seconds,
        voice_acknowledgement=base.voice_acknowledgement,
        voice_silence_feedback=base.voice_silence_feedback,
        voice_wake_enabled=base.voice_wake_enabled,
        voice_wake_words=base.voice_wake_words,
        voice_wake_cooldown_seconds=base.voice_wake_cooldown_seconds,
        voice_wake_backend=base.voice_wake_backend,
        voice_wake_fallback_to_transcript=base.voice_wake_fallback_to_transcript,
        iflytek_app_id=base.iflytek_app_id,
        iflytek_msc_library=base.iflytek_msc_library,
        iflytek_wake_resource=base.iflytek_wake_resource,
        iflytek_wake_threshold=base.iflytek_wake_threshold,
        voice_transcript_filter_enabled=base.voice_transcript_filter_enabled,
        weather_enabled=base.weather_enabled,
        weather_timeout_seconds=base.weather_timeout_seconds,
    )
