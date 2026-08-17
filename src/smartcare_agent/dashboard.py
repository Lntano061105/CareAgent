from __future__ import annotations

import argparse
import json
import queue
import re
import threading
import time
import uuid
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .agent import CareAgent, create_default_agent
from .maintenance import (
    FRESH_START_CONFIRMATION,
    SKILL_RESET_CONFIRMATION,
    prepare_fresh_dashboard_database,
    prepare_skill_reset_database,
)
from .model_gateway import NullTextModel
from .models import AgentRequest, AgentResult
from .safety import SafetyTriage


_USER_ID_RE = re.compile(r"[\w.-]{1,64}", re.UNICODE)
_SESSION_ID_RE = re.compile(r"[\w.-]{1,128}", re.UNICODE)
_SENSITIVE_KEYS = ("api_key", "secret", "password", "authorization", "access_token")


def _safe_json_value(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "[depth limited]"
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).lower()
            if any(marker in normalized for marker in _SENSITIVE_KEYS):
                cleaned[str(key)] = "[redacted]"
            else:
                cleaned[str(key)] = _safe_json_value(item, depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_safe_json_value(item, depth + 1) for item in value[:200]]
    if isinstance(value, str):
        return value if len(value) <= 6000 else value[:6000] + "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def _parse_tags(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    raw = payload.pop("tags_json", "[]")
    try:
        payload["tags"] = json.loads(raw) if raw else []
    except (TypeError, json.JSONDecodeError):
        payload["tags"] = []
    return payload


def _capability_summary(row: dict[str, Any]) -> dict[str, Any]:
    config = dict(row.get("config") or {})
    workflow = dict(config.get("workflow") or {})
    is_reminder = (
        row.get("template_name") == "scheduled_voice_notification"
        or row.get("name") == "active_health_reminder"
    )
    permissions = workflow.get("permissions") or []
    summary = {
        key: row.get(key)
        for key in ("id", "name", "template_name", "version", "status", "created_at", "activated_at", "error")
        if key in row
    }
    summary.update({
        "scope": config.get("scope"),
        "kind": config.get("kind"),
        "title": workflow.get("title") or ("生活提醒" if is_reminder else None),
        "description": (
            workflow.get("description")
            or ("由独立技能模型设计、对话模型理解自然说法，再由确定性调度器执行" if is_reminder else None)
        ),
        "permissions": permissions,
    })
    return _safe_json_value(summary)


@dataclass(slots=True)
class QueuedInteraction:
    id: str
    user_id: str
    session_id: str | None
    text: str
    source: str


class DashboardApplication:
    """Asynchronous test facade over the existing CareAgent and its audit store."""

    def __init__(self, agent: CareAgent, offline: bool = False, voice_service: Any | None = None):
        self.agent = agent
        self.offline = offline
        self.voice_service = voice_service
        self.index_html = files("smartcare_agent").joinpath("dashboard_assets/index.html").read_bytes()
        self._jobs: queue.Queue[QueuedInteraction | None] = queue.Queue()
        self._records: dict[str, dict[str, Any]] = {}
        self._record_order: list[str] = []
        self._lock = threading.RLock()
        self._worker = threading.Thread(
            target=self._run_jobs,
            name="smartcare-dashboard-interactions",
            daemon=True,
        )
        self._worker.start()

    def close(self) -> None:
        self._jobs.put(None)
        self._worker.join(timeout=3)

    def submit_interaction(
        self,
        text: str,
        user_id: str,
        session_id: str | None = None,
        source: str = "dashboard",
    ) -> dict[str, Any]:
        clean_text = str(text or "").strip()
        clean_user = str(user_id or "default").strip()
        clean_session = str(session_id or "").strip() or None
        if not clean_text:
            raise ValueError("请输入测试对话内容")
        if len(clean_text) > 4000:
            raise ValueError("单轮测试内容不能超过4000个字符")
        if not _USER_ID_RE.fullmatch(clean_user):
            raise ValueError("user_id只能包含文字、数字、下划线、点和短横线，最长64字符")
        if clean_session and not _SESSION_ID_RE.fullmatch(clean_session):
            raise ValueError("session_id格式无效")
        interaction_id = uuid.uuid4().hex
        now = time.time()
        safety = self.agent.safety.check(clean_text)
        acknowledgement = {
            "text": (
                safety.response or SafetyTriage.EMERGENCY_RESPONSE
                if safety.is_emergency
                else "好的，我收到啦，正在帮您处理。完成后我会马上告诉您结果。"
            ),
            "kind": "emergency" if safety.is_emergency else "received",
            "created_at": now,
        }
        record = {
            "id": interaction_id,
            "request_id": interaction_id,
            "user_id": clean_user,
            "session_id": clean_session,
            "text": clean_text,
            "source": source,
            "status": "queued",
            "stage": "等待智能体处理",
            "created_at": now,
            "started_at": None,
            "completed_at": None,
            "acknowledgement": acknowledgement,
            "result": None,
            "error": None,
        }
        with self._lock:
            self._records[interaction_id] = record
            self._record_order.insert(0, interaction_id)
            for stale_id in self._record_order[100:]:
                self._records.pop(stale_id, None)
            del self._record_order[100:]
        self._jobs.put(QueuedInteraction(interaction_id, clean_user, clean_session, clean_text, source))
        return _safe_json_value(record)

    def get_interaction(self, interaction_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(interaction_id)
            return _safe_json_value(dict(record)) if record else None

    def list_interactions(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            records = [
                dict(self._records[item_id])
                for item_id in self._record_order
                if self._records[item_id]["user_id"] == user_id
            ][:limit]
        return _safe_json_value(records)

    def wait_interaction(self, interaction_id: str, timeout: float = 10.0) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            record = self.get_interaction(interaction_id)
            if record and record.get("status") in {"completed", "failed"}:
                return record
            time.sleep(0.02)
        return self.get_interaction(interaction_id)

    def mark_notification_displayed(self, notification_id: str, user_id: str) -> dict[str, Any] | None:
        clean_user = str(user_id or "default").strip()
        if not _USER_ID_RE.fullmatch(clean_user):
            raise ValueError("user_id格式无效")
        clean_notification_id = str(notification_id or "").strip()
        if not re.fullmatch(r"[0-9a-f]{32}", clean_notification_id):
            raise ValueError("notification_id格式无效")
        return self.agent.repository.mark_notification_displayed(clean_notification_id, clean_user)

    def snapshot(
        self,
        user_id: str = "default",
        session_id: str | None = None,
        limit: int = 30,
        select_latest_session: bool = True,
    ) -> dict[str, Any]:
        clean_user = str(user_id or "default").strip()
        if not _USER_ID_RE.fullmatch(clean_user):
            raise ValueError("user_id格式无效")
        bounded_limit = max(5, min(int(limit), 100))
        repository = self.agent.repository
        sessions = repository.list_sessions(clean_user, bounded_limit)
        known_session_ids = {str(item["id"]) for item in sessions}
        selected_session = session_id if session_id in known_session_ids else None
        if selected_session is None and sessions and select_latest_session:
            selected_session = str(sessions[0]["id"])
        messages = repository.get_messages(selected_session, 100) if selected_session else []

        runs = repository.list_agent_runs(clean_user, bounded_limit)
        for run in runs:
            run["tool_calls"] = repository.list_tool_calls(str(run["id"]))

        capability_jobs = repository.list_capability_jobs(clean_user, bounded_limit)
        for job in capability_jobs:
            job.pop("config", None)
            job["events"] = repository.list_capability_build_events(str(job["id"]))

        facts = [_parse_tags(item) for item in repository.get_recent_facts(clean_user, bounded_limit)]
        active_capabilities = [
            _capability_summary(item) for item in repository.list_active_capabilities()
        ]
        notifications = repository.list_notifications(clean_user, bounded_limit)
        board_voice = (
            self.voice_service.status()
            if self.voice_service is not None
            else {
                "enabled": False,
                "running": False,
                "input_verified": False,
                "output_verified": False,
                "last_recorded_at": None,
                "last_spoken_at": None,
                "last_turn_at": None,
                "last_transcript": "",
                "error": None,
                "filter": {
                    "enabled": True,
                    "filtered_count": 0,
                    "last_reason": "",
                    "last_filtered_at": None,
                    "silence_timeout_count": 0,
                    "last_silence_timeout_at": None,
                },
                "vad": {
                    "requested_backend": "auto",
                    "backend": "unavailable",
                    "fallback_reason": "",
                },
                "timing": {
                    "asr_ms": None,
                    "agent_ms": None,
                    "answer_total_ms": None,
                    "tts_synthesis_ms": None,
                    "playback_ms": None,
                    "playback_started_at": None,
                    "acknowledgement_error": "",
                },
                "wake": {
                    "enabled": False,
                    "state": "disabled",
                    "words": [],
                    "detected": False,
                    "last_wake_at": None,
                    "last_wake_word": "",
                    "count": 0,
                    "backend": "disabled",
                    "local": False,
                    "fallback_reason": "",
                },
            }
        )
        payload = {
            "server_time": time.time(),
            "user_id": clean_user,
            "selected_session_id": selected_session,
            "model_configuration": self._model_configuration(),
            "counts": repository.dashboard_counts(clean_user),
            "interactions": self.list_interactions(clean_user, bounded_limit),
            "conversation": {
                "sessions": sessions,
                "messages": messages,
            },
            "runs": runs,
            "episodes": repository.list_episodes_for_user(clean_user, bounded_limit),
            "notifications": notifications,
            "memory": {
                "profile": repository.get_profile(clean_user),
                "facts": facts,
                "measurements": repository.get_measurements(clean_user, limit=bounded_limit),
                "medications": repository.list_medications(clean_user, active_only=False),
                "reminders": repository.list_reminders(clean_user, active_only=False),
            },
            "capability_evolution": {
                "active_capabilities": active_capabilities,
                "jobs": capability_jobs,
                "usage": repository.list_capability_usage_for_user(clean_user, bounded_limit),
                "scheduled_events": repository.list_scheduled_events(clean_user),
                "notifications": notifications,
            },
            "strategy_evolution": {
                "candidates": repository.list_strategy_candidates(bounded_limit),
                "replays": repository.list_replay_results(bounded_limit),
                "versions": repository.list_strategy_versions(bounded_limit),
            },
            "boundaries": {
                "emergency_triage_before_model": True,
                "health_metrics_require_validation": True,
                "dynamic_code_execution_allowed": False,
                "voice_output_verified": bool(board_voice.get("output_verified")),
                "board_voice": board_voice,
                "immutable_capability_versions_available": False,
            },
        }
        return _safe_json_value(payload)

    def _model_configuration(self) -> dict[str, Any]:
        settings = self.agent.settings
        conversation_configured = bool(
            settings.model_api_base and settings.model_api_key and settings.model_name
        )
        skill_configured = bool(
            settings.skill_model_api_base
            and settings.skill_model_api_key
            and settings.skill_model_name
        )
        return {
            "offline": self.offline,
            "conversation": {
                "name": settings.model_name or "NullTextModel",
                "configured": conversation_configured and not self.offline,
                "thinking_mode": "disabled",
            },
            "skill": {
                "name": settings.skill_model_name or settings.model_name or "NullTextModel",
                "configured": skill_configured and not self.offline,
                "independent": skill_configured and not self.offline,
                "fallback_to_conversation": conversation_configured and not skill_configured and not self.offline,
                "thinking_mode": "enabled" if skill_configured and not self.offline else "inherited_or_offline",
            },
        }

    def _run_jobs(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                self._jobs.task_done()
                return
            with self._lock:
                record = self._records.get(job.id)
                if record is not None:
                    record["status"] = "processing"
                    record["stage"] = "SafetyTriage → 规划 → 工具/技能 → 证据 → 回答 → 记忆与Episode"
                    record["started_at"] = time.time()
            try:
                def publish_progress(message: str, stage: str) -> None:
                    with self._lock:
                        active = self._records.get(job.id)
                        if active is None or active.get("status") in {"completed", "failed"}:
                            return
                        active["stage"] = stage
                        active["acknowledgement"] = {
                            "text": str(message),
                            "kind": "progress",
                            "created_at": time.time(),
                        }

                result = self.agent.run(AgentRequest(
                    job.text,
                    user_id=job.user_id,
                    session_id=job.session_id,
                    source=job.source,
                    request_id=job.id,
                ), progress_callback=publish_progress)
                result_payload = self._result_payload(result)
                with self._lock:
                    record = self._records.get(job.id)
                    if record is not None:
                        record["status"] = "completed" if result.status == "completed" else "failed"
                        record["stage"] = "处理完成" if result.status == "completed" else "智能体返回失败状态"
                        record["session_id"] = result.session_id
                        record["result"] = result_payload
                        record["completed_at"] = time.time()
            except Exception as exc:  # keep the real terminal reason visible to the test operator
                with self._lock:
                    record = self._records.get(job.id)
                    if record is not None:
                        record["status"] = "failed"
                        record["stage"] = "智能体执行异常"
                        record["error"] = f"{type(exc).__name__}: {exc}"
                        record["completed_at"] = time.time()
            finally:
                self._jobs.task_done()

    @staticmethod
    def _result_payload(result: AgentResult) -> dict[str, Any]:
        return _safe_json_value({
            "answer": result.answer,
            "intent": result.intent.value,
            "risk_level": result.risk_level.value,
            "status": result.status,
            "session_id": result.session_id,
            "request_id": result.request_id,
            "latency_ms": round(result.latency_ms, 2),
            "tool_calls": [
                {"name": item.name, "arguments": item.arguments}
                for item in result.tool_calls
            ],
            "evidence": [
                {
                    "tool_name": item.tool_name,
                    "success": item.success,
                    "data": item.data,
                    "error": item.error,
                    "duration_ms": round(item.duration_ms, 2),
                }
                for item in result.evidence
            ],
            "memory_updates": result.memory_updates,
        })


class DashboardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        application: DashboardApplication,
        verbose: bool = False,
    ):
        self.application = application
        self.verbose = verbose
        super().__init__(server_address, DashboardRequestHandler)


class DashboardRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: DashboardHTTPServer

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path in {"/", "/index.html"}:
                self._send_bytes(HTTPStatus.OK, self.server.application.index_html, "text/html; charset=utf-8")
                return
            if parsed.path == "/api/health":
                self._send_json(HTTPStatus.OK, {"status": "ok", "time": time.time()})
                return
            if parsed.path == "/api/state":
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", ["default"])[0]
                session_id = query.get("session_id", [None])[0]
                limit = int(query.get("limit", ["30"])[0])
                select_latest_session = query.get("new_session", ["0"])[0] not in {"1", "true", "yes"}
                self._send_json(
                    HTTPStatus.OK,
                    self.server.application.snapshot(
                        user_id,
                        session_id,
                        limit,
                        select_latest_session=select_latest_session,
                    ),
                )
                return
            if parsed.path.startswith("/api/interactions/"):
                interaction_id = parsed.path.rsplit("/", 1)[-1]
                record = self.server.application.get_interaction(interaction_id)
                if record is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "interaction_not_found"})
                else:
                    self._send_json(HTTPStatus.OK, record)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/notifications/") and parsed.path.endswith("/displayed"):
            try:
                parts = parsed.path.strip("/").split("/")
                if len(parts) != 4:
                    raise ValueError("通知确认路径无效")
                payload = self._read_json_body()
                notification = self.server.application.mark_notification_displayed(
                    parts[2],
                    str(payload.get("user_id") or "default"),
                )
                if notification is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "notification_not_found"})
                else:
                    self._send_json(HTTPStatus.OK, notification)
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if parsed.path != "/api/chat":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        try:
            payload = self._read_json_body()
            record = self.server.application.submit_interaction(
                text=str(payload.get("text") or ""),
                user_id=str(payload.get("user_id") or "default"),
                session_id=payload.get("session_id"),
                source=str(payload.get("source") or "dashboard"),
            )
            self._send_json(HTTPStatus.ACCEPTED, record)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 65536:
            raise ValueError("请求体大小无效")
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是JSON对象")
        return payload

    def _send_json(self, status: HTTPStatus, payload: Any) -> None:
        body = json.dumps(_safe_json_value(payload), ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_bytes(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:",
        )
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        if self.server.verbose:
            super().log_message(format, *args)


def create_dashboard_server(
    agent: CareAgent,
    host: str = "127.0.0.1",
    port: int = 8765,
    offline: bool = False,
    verbose: bool = False,
    voice_service: Any | None = None,
) -> tuple[DashboardHTTPServer, DashboardApplication]:
    application = DashboardApplication(agent, offline=offline, voice_service=voice_service)
    return DashboardHTTPServer((host, port), application, verbose=verbose), application


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SmartCare Agent实时测试与进化观测台")
    parser.add_argument("--db", default="data/smartcare_dashboard.db", help="SQLite数据库路径")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址；默认仅本机")
    parser.add_argument("--port", default=8765, type=int, help="监听端口")
    parser.add_argument("--offline", action="store_true", help="使用本地空模型，不发起真实模型调用")
    parser.add_argument("--verbose", action="store_true", help="输出HTTP访问日志")
    parser.add_argument(
        "--board-voice",
        action="store_true",
        help="在同一CareAgent进程中启动BM1684麦克风/扬声器语音循环",
    )
    parser.add_argument("--voice-user", default="expert_demo", help="板卡语音交互用户ID")
    parser.add_argument(
        "--voice-wake",
        action="store_true",
        help="为板卡语音显式启用唤醒词门控",
    )
    parser.add_argument(
        "--fresh-start",
        action="store_true",
        help="测试专用：启动前备份并清空数据库中的全部运行数据",
    )
    parser.add_argument(
        "--confirm-fresh-start",
        default="",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--clear-skills-on-start",
        action="store_true",
        help="测试专用：启动前清空动态技能、构建记录、技能状态和未执行提醒",
    )
    parser.add_argument(
        "--confirm-clear-skills",
        default="",
        help=argparse.SUPPRESS,
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.fresh_start and args.clear_skills_on_start:
        parser.error("--fresh-start与--clear-skills-on-start不能同时使用")
    if args.fresh_start:
        if args.confirm_fresh_start != FRESH_START_CONFIRMATION:
            parser.error(
                "--fresh-start必须同时提供 "
                f"--confirm-fresh-start {FRESH_START_CONFIRMATION}"
            )
        reset = prepare_fresh_dashboard_database(Path.cwd(), Path(args.db))
        print(f"空白测试启动：已清除 {reset['rows_cleared']} 条运行数据。")
        if reset["backup"]:
            print(f"清理前数据库备份：{reset['backup']}")
    if args.clear_skills_on_start:
        if args.confirm_clear_skills != SKILL_RESET_CONFIRMATION:
            parser.error(
                "--clear-skills-on-start必须同时提供 "
                f"--confirm-clear-skills {SKILL_RESET_CONFIRMATION}"
            )
        reset = prepare_skill_reset_database(Path.cwd(), Path(args.db))
        print(
            f"零技能测试启动：已清除 {reset['rows_cleared']} 条技能、提醒调度及相关通知数据；"
            "会话、健康记录和长期记忆保留。"
        )
    null_model = NullTextModel() if args.offline else None
    voice_service = None
    voice_output = None
    if args.board_voice:
        from .config import load_settings
        from .voice_filter import VoiceTranscriptFilter
        from .voice_runtime import (
            BoardVoiceRuntime,
            BoardVoiceService,
            ForegroundAwareNotificationVoiceOutput,
            configure_voice_wake,
            create_board_speech_stack,
        )

        try:
            voice_settings = load_settings(args.db)
            voice_stack = create_board_speech_stack(voice_settings)
            wake_selection = configure_voice_wake(
                voice_settings,
                voice_stack,
                enabled=voice_settings.voice_wake_enabled or args.voice_wake,
            )
            foreground_turn_lock = threading.RLock()
            voice_output = ForegroundAwareNotificationVoiceOutput(
                voice_stack.voice_output,
                foreground_turn_lock,
            )
        except Exception as exc:
            parser.error(f"板卡语音初始化失败：{exc}")
    agent = create_default_agent(
        args.db,
        model=null_model,
        skill_model=null_model,
        voice_output=voice_output,
    )
    if args.board_voice:
        voice_service = BoardVoiceService(BoardVoiceRuntime(
            agent,
            voice_stack.recorder,
            voice_stack.recognizer,
            voice_stack.voice_output,
            foreground_turn_lock=foreground_turn_lock,
            user_id=args.voice_user,
            acknowledge_routine=voice_settings.voice_acknowledgement,
            wake_matcher=wake_selection.matcher,
            wake_detector=wake_selection.detector,
            wake_backend_fallback_reason=wake_selection.fallback_reason,
            wake_cooldown_seconds=voice_settings.voice_wake_cooldown_seconds,
            silence_feedback_enabled=voice_settings.voice_silence_feedback,
            transcript_filter=VoiceTranscriptFilter(
                enabled=voice_settings.voice_transcript_filter_enabled
            ),
        ))
    server, application = create_dashboard_server(
        agent,
        host=args.host,
        port=args.port,
        offline=args.offline,
        verbose=args.verbose,
        voice_service=voice_service,
    )
    bound_host, bound_port = server.server_address[:2]
    print(f"SmartCare实时测试台：http://{bound_host}:{bound_port}")
    print("页面可提交真实多轮测试；长时技能创建在后台执行，页面会持续刷新审计阶段。")
    if voice_service is not None:
        voice_service.start()
        print("板卡语音循环已启动；语音转写会进入同一CareAgent安全与审计链。")
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        print("提示：当前监听非本机地址，仅应在受控测试网络中使用。")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        if voice_service is not None:
            voice_service.stop()
        server.shutdown()
        server.server_close()
        application.close()
        agent.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
