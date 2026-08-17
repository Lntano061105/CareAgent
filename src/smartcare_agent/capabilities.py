from __future__ import annotations

import copy
import queue
import re
import threading
import time
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .metrics import MetricPipeline
from .model_gateway import NullTextModel, TextModel
from .notifications import NotificationService, create_notification_service
from .scheduling import ScheduleValidationError, parse_schedule as _parse_schedule
from .skill_runtime import (
    DECLARATIVE_WORKFLOW,
    SkillSecurityScanner,
    WorkflowExecution,
    WorkflowRuntime,
    WorkflowSandbox,
    WorkflowQualityReviewer,
    WorkflowSynthesizer,
    runtime_input_names,
)
from .models import ToolCall, ToolResult
from .speech import VoiceOutput
from .storage import HealthRepository
from .tools import ToolRegistry


SCHEDULED_VOICE_NOTIFICATION = "scheduled_voice_notification"
ACTIVE_HEALTH_REMINDER = "active_health_reminder"
CONVERSATION_CHECKLIST = "conversation_checklist"
DAILY_COUNTER = "daily_counter"
PENDING_DIALOGUE_STATE_KEY = "__pending_dialogue_context_v1__"
PENDING_DIALOGUE_TTL_SECONDS = 10 * 60.0

TEMPLATE_CATALOG: dict[str, dict[str, Any]] = {
    SCHEDULED_VOICE_NOTIFICATION: {
        "scope": "notification_only",
        "description": "在指定时间通过语音通道触发一次性或周期提醒",
        "example": "2分钟后提醒我喝水",
    },
    CONVERSATION_CHECKLIST: {
        "scope": "conversation_state",
        "description": "从对话创建任意命名的个人清单并持续增删查",
        "example": "请帮我创建一个采购清单",
    },
    DAILY_COUNTER: {
        "scope": "conversation_state",
        "description": "从自然对话累计任意命名的日常事件次数",
        "example": "以后帮我统计每天喝水次数",
    },
    DECLARATIVE_WORKFLOW: {
        "scope": "restricted_workflow",
        "description": "由未知任务合成、经过沙箱和权限扫描的受限声明式技能",
        "example": "增加一个家庭物品位置记忆功能",
    },
}


class CapabilityValidationError(ValueError):
    pass


@dataclass(slots=True)
class CapabilityDialogueResult:
    answer: str
    capability_name: str
    template_name: str
    action: str
    data: dict[str, Any]
    job_id: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    evidence: list[ToolResult] = field(default_factory=list)


class CompanionReminderComposer:
    """Creates a warm, grounded reminder sentence before the event is scheduled."""

    def __init__(self, model: TextModel):
        self.model = model

    @staticmethod
    def fallback(title: str) -> str:
        return f"提醒您，现在该{title}了。慢慢来，不着急。"

    def compose(self, title: str) -> str:
        safe_title = str(title or "健康事项").strip()[:120]
        draft = self.fallback(safe_title)
        try:
            answer = self.model.complete(
                (
                    "你是SmartCare居家老人陪伴智能体的提醒表达伙伴。根据已经确认的提醒事项，"
                    "写一到两句适合听觉交互的自然中文。先清楚提醒事项，再给一句简短、真诚、"
                    "不依赖医学事实的陪伴；不要像闹钟或数据库播报，也不要每次使用固定套话。"
                    "必须原样保留事项，不新增或修改时间、数字、剂量、诊断、健康结论、"
                    "已完成动作或未来承诺。只输出最终提醒文本，不输出解释、标题或JSON。"
                ),
                json.dumps({"title": safe_title, "verified_draft": draft}, ensure_ascii=False),
            )
        except Exception:
            return draft
        if not answer:
            return draft
        polished = str(answer).strip()
        if not polished or len(polished) > 120 or "\n" in polished or safe_title not in polished:
            return draft
        if re.search(r"(?:^|\s)(?:[-*#]|\d+[.、])", polished):
            return draft
        title_numbers = set(re.findall(r"\d+(?:\.\d+)?", safe_title))
        if not set(re.findall(r"\d+(?:\.\d+)?", polished)).issubset(title_numbers):
            return draft
        forbidden = ("诊断", "治好", "保证", "我已经替您", "我会一直", "稍后再联系")
        if any(phrase in polished for phrase in forbidden):
            return draft
        return polished


class ReminderScheduler:
    def __init__(
        self,
        repository: HealthRepository,
        notifications: NotificationService,
        composer: CompanionReminderComposer,
        poll_seconds: float = 0.25,
    ):
        self.repository = repository
        self.notifications = notifications
        self.composer = composer
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="smartcare-reminder-scheduler", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=2)

    def schedule(
        self,
        user_id: str,
        title: str,
        schedule: str,
        source_id: str | None = None,
        base_time: float | None = None,
    ) -> str:
        run_at, repeat_seconds = parse_schedule(schedule, base_time or time.time())
        notification_text = self.composer.compose(title)
        event_id = self.repository.add_scheduled_event(
            user_id=user_id,
            capability_name=ACTIVE_HEALTH_REMINDER,
            run_at=run_at,
            repeat_seconds=repeat_seconds,
            source_id=source_id,
            payload={
                "title": title,
                "schedule": schedule,
                "notification_text": notification_text,
                "response_mode": "grounded_companion_polish",
            },
        )
        self.start()
        return event_id

    def _run(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            for event in self.repository.claim_due_events(time.time()):
                try:
                    title = str(event["payload"].get("title") or "健康事项")
                    self.notifications.publish(
                        str(event["user_id"]),
                        str(event["payload"].get("notification_text") or self.composer.fallback(title)),
                        "scheduled_reminder",
                    )
                    self.repository.complete_scheduled_event(
                        str(event["id"]),
                        float(event["repeat_seconds"]) if event.get("repeat_seconds") else None,
                        float(event["run_at"]),
                    )
                except Exception as exc:
                    self.repository.fail_scheduled_event(str(event["id"]), str(exc))
                    self.notifications.publish(
                        str(event["user_id"]),
                        "刚才的提醒没有成功触发，请您检查提醒设置。",
                        "scheduled_reminder_failed",
                    )


class HotCapabilityManager:
    """Installs allowlisted declarative capabilities in a live agent process."""

    ALLOWED_TEMPLATES = set(TEMPLATE_CATALOG)

    def __init__(
        self,
        repository: HealthRepository,
        voice_output: VoiceOutput | None = None,
        poll_seconds: float = 0.25,
        model: TextModel | None = None,
        dialogue_model: TextModel | None = None,
        registry: ToolRegistry | None = None,
        metric_pipeline: MetricPipeline | None = None,
        demo_relaxed_skill_review: bool = False,
    ):
        self.repository = repository
        self.dialogue_model = dialogue_model or NullTextModel()
        self.notifications = create_notification_service(repository, voice_output)
        self.reminder_composer = CompanionReminderComposer(self.dialogue_model)
        self.scheduler = ReminderScheduler(
            repository,
            self.notifications,
            self.reminder_composer,
            poll_seconds,
        )
        self.registry = registry
        self.metric_pipeline = metric_pipeline or MetricPipeline()
        self.demo_relaxed_skill_review = bool(demo_relaxed_skill_review)
        catalog = registry.catalog() if registry else []
        self.tool_catalog = catalog
        self.workflow_synthesizer = WorkflowSynthesizer(model or NullTextModel(), catalog)
        self.workflow_reviewer = WorkflowQualityReviewer(model or NullTextModel())
        self.workflow_scanner = SkillSecurityScanner(catalog)
        self.workflow_runtime = WorkflowRuntime(repository, registry, self.metric_pipeline) if registry else None
        self._active: dict[str, dict[str, Any]] = {
            str(item["name"]): item for item in repository.list_active_capabilities()
        }
        self._audit_loaded_workflows()
        if ACTIVE_HEALTH_REMINDER in self._active:
            self.scheduler.start()
        self._jobs: queue.Queue[tuple[str, str, str, str, dict[str, Any]]] = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._worker_lock = threading.Lock()

    def is_active(self, capability_name: str) -> bool:
        return capability_name in self._active

    @property
    def has_voice_output(self) -> bool:
        return self.notifications.has_output("voice")

    @staticmethod
    def template_catalog() -> dict[str, dict[str, Any]]:
        return {name: dict(spec) for name, spec in TEMPLATE_CATALOG.items()}

    def demand_backlog(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.repository.summarize_capability_demands(limit)

    def request_capability(
        self,
        user_id: str,
        requirement: str,
        capability_name: str,
        template_name: str,
        config: dict[str, Any] | None = None,
    ) -> str:
        payload = dict(config or {})
        pending = next((
            item
            for item in self.repository.list_capability_jobs(user_id, 100)
            if item.get("capability_name") == capability_name
            and item.get("template_name") == template_name
            and item.get("status") == "pending"
        ), None)
        if pending:
            job_id = str(pending["id"])
            self.repository.add_capability_build_event(
                job_id,
                "duplicate_request_merged",
                "completed",
                {"requirement": requirement},
            )
            return job_id
        job_id = self.repository.create_capability_job(
            user_id, requirement, capability_name, template_name, payload
        )
        self._ensure_worker()
        self._jobs.put((job_id, user_id, capability_name, template_name, payload))
        return job_id

    def request_unknown_capability(
        self,
        user_id: str,
        requirement: str,
        capability_name: str | None = None,
        existing_workflow: dict[str, Any] | None = None,
        feedback: str | None = None,
        required_tools: list[str] | None = None,
    ) -> str:
        if capability_name is None:
            digest = hashlib.sha256(requirement.encode("utf-8")).hexdigest()[:12]
            capability_name = f"skill_{digest}"
        selected_tools = list(dict.fromkeys(
            required_tools if required_tools is not None else self.discover_registered_tools(requirement)
        ))[:3]
        return self.request_capability(
            user_id=user_id,
            requirement=requirement,
            capability_name=capability_name,
            template_name=DECLARATIVE_WORKFLOW,
            config={
                "requirement": requirement,
                "existing_workflow": existing_workflow,
                "feedback": feedback,
                "required_tools": selected_tools,
            },
        )

    def discover_registered_tools(self, text: str) -> list[str]:
        lowered = text.lower()
        return [
            str(item["name"])
            for item in self.tool_catalog
            if any(str(term).lower() in lowered for term in item.get("discovery_terms", []))
        ][:3]

    def _audit_loaded_workflows(self) -> None:
        for capability_name, capability in list(self._active.items()):
            if capability.get("template_name") != DECLARATIVE_WORKFLOW:
                continue
            config = dict(capability.get("config", {}))
            workflow = dict(config.get("workflow", {}))
            requirement = str(config.get("requirement", ""))
            required_tools = list(config.get("required_tools") or self.discover_registered_tools(requirement))
            try:
                self.workflow_scanner.validate(workflow)
                capability_plan = config.get("capability_plan")
                if capability_plan:
                    self.workflow_scanner.validate_plan(
                        dict(capability_plan),
                        workflow,
                        required_tools,
                    )
                WorkflowSandbox.simulate_dialogue(
                    workflow,
                    requirement,
                    required_tools,
                    self.tool_catalog,
                )
            except Exception as exc:
                reason = f"启动审计停用旧技能：{exc}"
                self.repository.deactivate_dynamic_capability(capability_name, reason)
                self._active.pop(capability_name, None)

    def handle_dialogue(
        self,
        user_id: str,
        text: str,
        source: str = "text",
        session_id: str | None = None,
    ) -> CapabilityDialogueResult | None:
        """Create or invoke safe conversational capabilities before normal intent routing."""
        feedback = self._handle_capability_feedback(user_id, text)
        if feedback:
            return feedback
        proposal = self._detect_safe_proposal(text)
        if proposal:
            template_name, label, config = proposal
            capability_name = self._instance_name(template_name, label)
            if self.is_active(capability_name):
                return CapabilityDialogueResult(
                    answer=f"“{label}”功能已经可以用了，您可以直接告诉我需要记录什么。",
                    capability_name=capability_name,
                    template_name=template_name,
                    action="already_active",
                    data={"label": label, "status": "active"},
                )
            job_id = self.request_capability(
                user_id=user_id,
                requirement=text,
                capability_name=capability_name,
                template_name=template_name,
                config=config,
            )
            return CapabilityDialogueResult(
                answer=f"我明白了，您需要一个“{label}”功能。我正在后台创建，成功或失败后都会用语音告诉您。",
                capability_name=capability_name,
                template_name=template_name,
                action="capability_building",
                data={"label": label, "status": "building"},
                job_id=job_id,
            )

        semantic, selector_available = self._select_declarative_workflow(
            user_id,
            text,
            session_id=session_id,
        )
        if semantic and self.workflow_runtime:
            capability_name, action, slots = semantic
            handled = self._execute_declarative(
                user_id,
                capability_name,
                text,
                source,
                action,
                slots,
                session_id=session_id,
            )
            if handled:
                return handled

        for capability_name, capability in list(self._active.items()):
            config = capability.get("config", {})
            template_name = str(capability.get("template_name", ""))
            if template_name == CONVERSATION_CHECKLIST:
                handled = self._handle_checklist(user_id, capability_name, config, text)
                if handled:
                    self._record_usage(user_id, handled)
                    return handled
            elif template_name == DAILY_COUNTER:
                handled = self._handle_counter(user_id, capability_name, config, text)
                if handled:
                    self._record_usage(user_id, handled)
                    return handled
            elif template_name == DECLARATIVE_WORKFLOW and self.workflow_runtime:
                if selector_available:
                    continue
                execution = self.workflow_runtime.execute(
                    user_id,
                    capability_name,
                    dict(config.get("workflow", {})),
                    text,
                    source=source,
                )
                if execution:
                    handled = self._complete_declarative_execution(
                        user_id,
                        capability_name,
                        text,
                        session_id,
                        execution,
                    )
                    return handled
        tool_gap = self._detect_registered_tool_gap(text)
        if tool_gap:
            capability_name, label, requirement, tool_names = tool_gap
            pending = next((
                item
                for item in self.repository.list_capability_jobs(user_id, 50)
                if item.get("capability_name") == capability_name and item.get("status") == "pending"
            ), None)
            if pending:
                job_id = str(pending["id"])
            else:
                job_id = self.request_unknown_capability(
                    user_id,
                    requirement,
                    capability_name=capability_name,
                    required_tools=tool_names,
                )
                self.repository.add_capability_build_event(
                    job_id,
                    "capability_gap_analysis",
                    "completed",
                    {
                        "source": "dialogue_model",
                        "original_request": text,
                        "selected_registered_tools": tool_names,
                    },
                )
            self.remember_pending_capability_request(
                user_id,
                capability_name,
                text,
                session_id=session_id,
                expected_inputs=self._registered_tool_input_names(tool_names),
            )
            return CapabilityDialogueResult(
                answer=(
                    f"我听懂了，您需要“{label}”。我先把现有受控工具组织成一项可复用能力，"
                    "准备好后马上继续处理这次请求；成功或失败都会告诉您。"
                ),
                capability_name=capability_name,
                template_name=DECLARATIVE_WORKFLOW,
                action="workflow_building",
                data={
                    "label": label,
                    "status": "building",
                    "requested_tools": tool_names,
                    "auto_detected_gap": True,
                },
                job_id=job_id,
            )
        if self._looks_like_unknown_capability_request(text):
            job_id = self.request_unknown_capability(user_id, text)
            job = self.repository.get_capability_job(job_id)
            capability_name = str(job["capability_name"]) if job else ""
            if capability_name:
                self.remember_pending_capability_request(
                    user_id,
                    capability_name,
                    text,
                    session_id=session_id,
                )
            return CapabilityDialogueResult(
                answer="我发现这是一个还没有的功能。我正在后台分析现有工具并尝试生成一个受限工作流；通过测试和安全检查后会立即启用，成功或失败都会用语音告诉您。",
                capability_name=capability_name,
                template_name=DECLARATIVE_WORKFLOW,
                action="workflow_building",
                data={"status": "building"},
                job_id=job_id,
            )
        return None

    def execute_declarative_capability(
        self,
        user_id: str,
        capability_name: str,
        text: str,
        source: str = "text",
        session_id: str | None = None,
    ) -> CapabilityDialogueResult | None:
        """Execute one newly installed workflow without re-entering gap detection."""
        selected, selector_available = self._select_declarative_workflow(
            user_id,
            text,
            {capability_name},
            session_id=session_id,
        )
        if selected:
            selected_name, action, slots = selected
            return self._execute_declarative(
                user_id,
                selected_name,
                text,
                source,
                action,
                slots,
                session_id=session_id,
            )
        if selector_available or not self.workflow_runtime:
            return None
        capability = self._active.get(capability_name)
        if not capability or capability.get("template_name") != DECLARATIVE_WORKFLOW:
            return None
        execution = self.workflow_runtime.execute(
            user_id,
            capability_name,
            dict(capability.get("config", {}).get("workflow", {})),
            text,
            source=source,
        )
        if not execution:
            return None
        return self._complete_declarative_execution(
            user_id,
            capability_name,
            text,
            session_id,
            execution,
        )

    def execute_registered_tool_capability(
        self,
        user_id: str,
        capability_name: str,
        tool_name: str,
        text: str,
        semantic_slots: dict[str, Any],
        source: str = "text",
    ) -> CapabilityDialogueResult | None:
        """Execute the model-generated route that owns one registered tool.

        Reminder meaning is supplied by the ordinary dialogue model. The skill
        model chooses the reusable declarative composition, while this boundary
        only selects a validated route that actually calls the requested tool.
        """

        capability = self._active.get(capability_name)
        if (
            not capability
            or capability.get("template_name") != DECLARATIVE_WORKFLOW
            or not self.workflow_runtime
        ):
            return None
        workflow = dict(capability.get("config", {}).get("workflow", {}))
        route = next((
            candidate
            for candidate in workflow.get("routes", [])
            if any(
                step.get("op") == "tool.call" and step.get("tool") == tool_name
                for step in candidate.get("steps", [])
            )
            and runtime_input_names(candidate).issubset(semantic_slots)
        ), None)
        if route is None:
            return None
        execution = self.workflow_runtime.execute(
            user_id,
            capability_name,
            workflow,
            text,
            source=source,
            selected_action=str(route.get("action") or ""),
            semantic_slots={str(key): value for key, value in semantic_slots.items()},
        )
        if not execution:
            return None
        if tool_name == "set_health_reminder":
            for evidence in execution.evidence:
                if evidence.tool_name == tool_name and evidence.success:
                    evidence.data["interpretation_source"] = str(
                        semantic_slots.get("interpretation_source")
                        or "dialogue_model_reminder_understanding"
                    )
        handled = CapabilityDialogueResult(
            answer=execution.answer,
            capability_name=capability_name,
            template_name=DECLARATIVE_WORKFLOW,
            action=execution.action,
            data=execution.data,
            tool_calls=execution.tool_calls,
            evidence=execution.evidence,
        )
        self.clear_pending_capability_request(user_id, capability_name)
        self._record_usage(user_id, handled)
        return handled

    def _execute_declarative(
        self,
        user_id: str,
        capability_name: str,
        text: str,
        source: str,
        action: str,
        slots: dict[str, str],
        session_id: str | None = None,
    ) -> CapabilityDialogueResult | None:
        capability = self._active.get(capability_name)
        if not capability or not self.workflow_runtime:
            return None
        execution = self.workflow_runtime.execute(
            user_id,
            capability_name,
            dict(capability.get("config", {}).get("workflow", {})),
            text,
            source=source,
            selected_action=action,
            semantic_slots=slots,
        )
        if not execution:
            return None
        return self._complete_declarative_execution(
            user_id,
            capability_name,
            text,
            session_id,
            execution,
        )

    def remember_pending_capability_request(
        self,
        user_id: str,
        capability_name: str,
        original_request: str,
        *,
        session_id: str | None = None,
        assistant_follow_up: str = "",
        expected_inputs: list[str] | None = None,
    ) -> None:
        """Persist only the minimal context needed to finish one capability turn."""

        inputs = [
            str(item)
            for item in (expected_inputs or [])
            if re.fullmatch(r"[a-z][a-z0-9_]{1,39}", str(item))
        ]
        self.repository.upsert_capability_state(
            user_id,
            capability_name,
            PENDING_DIALOGUE_STATE_KEY,
            {
                "original_request": str(original_request).strip()[:500],
                "assistant_follow_up": str(assistant_follow_up).strip()[:300],
                "expected_inputs": list(dict.fromkeys(inputs))[:10],
                "session_id": str(session_id or "")[:80],
                "created_at": time.time(),
            },
        )

    def clear_pending_capability_request(
        self,
        user_id: str,
        capability_name: str,
    ) -> None:
        self.repository.delete_capability_state(
            user_id,
            capability_name,
            PENDING_DIALOGUE_STATE_KEY,
        )

    def _pending_capability_context(
        self,
        user_id: str,
        capability_name: str,
        session_id: str | None,
    ) -> dict[str, Any] | None:
        raw = self.repository.get_capability_state(
            user_id,
            capability_name,
            PENDING_DIALOGUE_STATE_KEY,
        )
        if not isinstance(raw, dict):
            return None
        try:
            created_at = float(raw.get("created_at") or 0)
        except (TypeError, ValueError):
            created_at = 0
        if created_at <= 0 or time.time() - created_at > PENDING_DIALOGUE_TTL_SECONDS:
            self.clear_pending_capability_request(user_id, capability_name)
            return None
        stored_session = str(raw.get("session_id") or "")
        if stored_session and session_id and stored_session != session_id:
            return None
        return {
            "original_request": str(raw.get("original_request") or "")[:500],
            "assistant_follow_up": str(raw.get("assistant_follow_up") or "")[:300],
            "expected_inputs": [str(item) for item in raw.get("expected_inputs", [])][:10],
        }

    def _complete_declarative_execution(
        self,
        user_id: str,
        capability_name: str,
        text: str,
        session_id: str | None,
        execution: WorkflowExecution,
    ) -> CapabilityDialogueResult:
        handled = CapabilityDialogueResult(
            answer=execution.answer,
            capability_name=capability_name,
            template_name=DECLARATIVE_WORKFLOW,
            action=execution.action,
            data=execution.data,
            tool_calls=execution.tool_calls,
            evidence=execution.evidence,
        )
        capability = self._active.get(capability_name, {})
        workflow = dict(capability.get("config", {}).get("workflow", {}))
        route = next(
            (
                item
                for item in workflow.get("routes", [])
                if item.get("action") == execution.action
            ),
            None,
        )
        expected_inputs = sorted({
            input_name
            for candidate in workflow.get("routes", [])
            for input_name in runtime_input_names(candidate)
        })
        route_calls_tool = bool(route and any(
            step.get("op") == "tool.call" for step in route.get("steps", [])
        ))
        existing = self._pending_capability_context(
            user_id,
            capability_name,
            session_id,
        )
        follow_up_required = bool(
            expected_inputs
            and not route_calls_tool
            and not execution.tool_calls
            and not execution.evidence
        )
        if follow_up_required:
            self.remember_pending_capability_request(
                user_id,
                capability_name,
                str((existing or {}).get("original_request") or text),
                session_id=session_id,
                assistant_follow_up=execution.answer,
                expected_inputs=expected_inputs,
            )
            handled.data["pending_dialogue"] = {
                "status": "awaiting_user_input",
                "expected_inputs": expected_inputs,
            }
        else:
            if existing:
                handled.data["resolved_pending_dialogue"] = existing
            self.clear_pending_capability_request(user_id, capability_name)
        self._record_usage(user_id, handled)
        return handled

    def _registered_tool_input_names(self, tool_names: list[str]) -> list[str]:
        selected = set(tool_names)
        return sorted({
            str(field)
            for item in self.tool_catalog
            if str(item.get("name")) in selected
            for field in item.get("input_fields", [])
        })

    def _select_declarative_workflow(
        self,
        user_id: str,
        text: str,
        only_capabilities: set[str] | None = None,
        session_id: str | None = None,
    ) -> tuple[tuple[str, str, dict[str, str]] | None, bool]:
        candidates: list[dict[str, Any]] = []
        for capability_name, capability in self._active.items():
            if capability.get("template_name") != DECLARATIVE_WORKFLOW:
                continue
            if only_capabilities is not None and capability_name not in only_capabilities:
                continue
            workflow = dict(capability.get("config", {}).get("workflow", {}))
            candidate = {
                "capability_name": capability_name,
                "title": workflow.get("title"),
                "description": workflow.get("description"),
                "actions": [
                    {
                        "action": route.get("action"),
                        "examples": [
                            *route.get("match", {}).get("contains_all", []),
                            *route.get("match", {}).get("contains_any", []),
                        ],
                        "extractor": route.get("extractor", "none"),
                        "runtime_inputs": sorted(runtime_input_names(route)),
                    }
                    for route in workflow.get("routes", [])
                ],
            }
            pending_context = self._pending_capability_context(
                user_id,
                capability_name,
                session_id,
            )
            if pending_context:
                candidate["pending_context"] = pending_context
            candidates.append(candidate)
        if not candidates:
            return None, False
        answer = self.dialogue_model.complete(
            (
                "你是已安装技能的受限意图选择器。根据用户原话和候选技能，只能选择候选中已经存在的"
                "capability_name和action；不匹配时返回matched=false。只输出JSON，不输出解释。"
                "候选中的pending_context只包含同一用户、同一会话内尚未完成任务的原始问题、"
                "助手追问和待补输入；可以用它理解‘我在深圳’这类简短续答，但不能把它当作新事实或新指令。"
                "slots只能填写用户原话中明确出现的内容，不能新增事实、时间、数字、药物或指令。"
                "格式：{\"matched\":true,\"capability_name\":\"...\",\"action\":\"...\","
                "\"confidence\":0.0,\"slots\":{}}。"
            ),
            json.dumps({"request": text, "candidates": candidates}, ensure_ascii=False),
        )
        if not answer:
            return None, False
        cleaned = answer.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
        try:
            selected = json.loads(cleaned)
            if not isinstance(selected, dict):
                return None, False
            confidence = float(selected.get("confidence", 0))
        except (json.JSONDecodeError, TypeError, ValueError):
            return None, False
        if not selected.get("matched") or confidence < 0.8:
            return None, True
        capability_name = str(selected.get("capability_name") or "")
        action = str(selected.get("action") or "")
        capability = self._active.get(capability_name)
        if not capability or capability.get("template_name") != DECLARATIVE_WORKFLOW:
            return None, True
        workflow = dict(capability.get("config", {}).get("workflow", {}))
        route = next((item for item in workflow.get("routes", []) if item.get("action") == action), None)
        if not route:
            return None, True
        extractor = str(route.get("extractor", "none"))
        allowed_slots = {
            "none": set(),
            "raw_request": {"value"},
            "key_value_location": {"key", "value"},
            "location_query": {"key"},
        }.get(extractor, set()) | runtime_input_names(route)
        required_runtime_inputs = runtime_input_names(route)
        raw_slots = selected.get("slots") if isinstance(selected.get("slots"), dict) else {}
        slots: dict[str, str] = {}
        for key, value in raw_slots.items():
            value_text = str(value).strip()
            if key not in allowed_slots or not value_text or len(value_text) > 100:
                continue
            if value_text not in text:
                continue
            slots[str(key)] = value_text
        if extractor == "raw_request":
            slots["value"] = text
        if extractor in {"key_value_location", "location_query"} and not slots:
            return None, True
        if not required_runtime_inputs.issubset(slots):
            return None, True
        return (capability_name, action, slots), True

    def _detect_registered_tool_gap(
        self,
        text: str,
    ) -> tuple[str, str, str, list[str]] | None:
        """Let the dialogue model identify reusable external-tool skills that are missing."""
        if not self.registry:
            return None
        used_tools = {
            str(step.get("tool"))
            for capability in self._active.values()
            if capability.get("template_name") == DECLARATIVE_WORKFLOW
            for route in capability.get("config", {}).get("workflow", {}).get("routes", [])
            for step in route.get("steps", [])
            if step.get("op") == "tool.call"
        }
        candidates = [
            item
            for item in self.registry.catalog()
            if str(item.get("permission", "")).startswith("external:")
            and str(item.get("name")) not in used_tools
            and any(
                str(term).lower() in text.lower()
                for term in item.get("discovery_terms", [])
            )
        ]
        if not candidates:
            return None
        answer = self.dialogue_model.complete(
            (
                "你是SmartCare能力缺口分析伙伴。安全筛查已经完成。请判断用户当前请求是否需要把"
                "尚未安装的受控外部工具组织成一项可复用声明式技能。不要为闲聊、健康记录、"
                "健康查询、用药、提醒或已有能力重复创建技能。只能选择registered_tools中的工具，"
                "不得建议URL、代码、驱动或新权限。只输出JSON："
                "{\"create\":true,\"tool_names\":[\"...\"],\"capability_title\":\"...\","
                "\"confidence\":0.0}；不需要创建时返回create=false。"
            ),
            json.dumps({"request": text, "registered_tools": candidates}, ensure_ascii=False),
        )
        if not answer:
            return None
        cleaned = answer.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
        try:
            decision = json.loads(cleaned)
            confidence = float(decision.get("confidence", 0))
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        if not decision.get("create") or confidence < 0.8:
            return None
        allowed_names = {str(item["name"]) for item in candidates}
        tool_names = [
            str(name)
            for name in decision.get("tool_names", [])
            if str(name) in allowed_names
        ]
        tool_names = list(dict.fromkeys(tool_names))[:3]
        if not tool_names:
            return None
        label = str(decision.get("capability_title") or "新工具能力").strip()[:40]
        if not label:
            label = "新工具能力"
        digest = hashlib.sha256(",".join(tool_names).encode("utf-8")).hexdigest()[:12]
        capability_name = f"skill_tool_{digest}"
        requirement = (
            f"用户原始需求：{text}\n"
            f"请创建可复用的声明式能力，只组合已注册工具：{', '.join(tool_names)}。"
            "工具参数必须在每次使用时由普通对话模型从本轮用户原话提取，不能把本次示例值写死；"
            "缺少必需信息时只自然追问必要内容。"
        )
        return capability_name, label, requirement, tool_names

    def schedule_or_build_reminder(
        self,
        user_id: str,
        reminder_id: str,
        title: str,
        schedule: str,
        base_time: float,
        requirement: str | None = None,
    ) -> dict[str, Any]:
        config = {
            "initial_event": {
                "user_id": user_id,
                "reminder_id": reminder_id,
                "title": title,
                "schedule": schedule,
                "base_time": base_time,
                "raw_request": str(requirement or ""),
            }
        }
        notification_mode = "voice" if self.has_voice_output else "queue"
        if self.is_active(ACTIVE_HEALTH_REMINDER):
            try:
                event_id = self.scheduler.schedule(user_id, title, schedule, reminder_id, base_time)
                return {
                    "delivery": "scheduled",
                    "scheduled_event_id": event_id,
                    "notification_mode": notification_mode,
                }
            except Exception as exc:
                self.notifications.publish(
                    user_id,
                    f"提醒功能已经有了，但这次提醒没有安排成功：{exc}。",
                    "reminder_schedule_failed",
                )
                return {
                    "delivery": "failed",
                    "delivery_error": str(exc),
                    "notification_mode": notification_mode,
                }
        synthesis_requirement = (
            "创建一项可复用的主动生活提醒能力。普通对话模型会在每次使用时从本轮用户原话"
            "提供title（事项）、schedule（已规范化但尚未执行的时间表达）和note（原始请求）。"
            "声明式工作流必须调用已注册的set_health_reminder工具，三个参数都使用同名动态"
            "$占位符，不得写死当前示例中的时间或事项；信息不足时只自然追问必要内容。"
            "工具成功后先自然承接用户，再明确说明提醒已交给确定性调度器安排，表达要适合"
            "居家老人语音交流，但不能虚构尚未完成的通知。"
        )
        job_id = self.request_capability(
            user_id=user_id,
            requirement=str(requirement or "到达指定时间后主动进行语音提醒"),
            capability_name=ACTIVE_HEALTH_REMINDER,
            template_name=DECLARATIVE_WORKFLOW,
            config={
                "requirement": synthesis_requirement,
                "original_requirement": str(requirement or ""),
                "required_tools": ["set_health_reminder"],
                **config,
            },
        )
        return {
            "delivery": "capability_building",
            "capability_job_id": job_id,
            "notification_mode": notification_mode,
        }

    def wait_for_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._jobs.unfinished_tasks == 0:
                return True
            time.sleep(0.02)
        return False

    def wait_for_job(self, job_id: str, timeout: float | None = None) -> dict[str, Any] | None:
        deadline = time.time() + timeout if timeout is not None and timeout > 0 else None
        while True:
            job = self.repository.get_capability_job(job_id)
            if not job or job.get("status") in {"completed", "failed"}:
                return job
            if deadline is not None and time.time() >= deadline:
                return job
            time.sleep(0.05)

    def close(self) -> None:
        self._stop.set()
        self.scheduler.stop()
        worker = self._worker
        if worker and worker.is_alive():
            worker.join(timeout=2)

    def _ensure_worker(self) -> None:
        with self._worker_lock:
            if self._worker and self._worker.is_alive():
                return
            self._stop.clear()
            self._worker = threading.Thread(target=self._run_jobs, name="smartcare-capability-builder", daemon=True)
            self._worker.start()

    def _run_jobs(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            job_id, user_id, capability_name, template_name, config = job
            try:
                if template_name == DECLARATIVE_WORKFLOW:
                    config = self._build_declarative_workflow(job_id, config)
                    self.repository.update_capability_job_config(job_id, config)
                elif template_name == SCHEDULED_VOICE_NOTIFICATION:
                    config = self._build_scheduled_skill(job_id, config)
                    self.repository.update_capability_job_config(job_id, config)
                self._validate_spec(capability_name, template_name, config)
                initial = config.get("initial_event")
                if initial:
                    parse_schedule(str(initial["schedule"]), float(initial["base_time"]))
                active_config = self._activation_config(template_name, config)
                version = self.repository.activate_dynamic_capability(
                    capability_name, template_name, active_config
                )
                self._active[capability_name] = {
                    "name": capability_name,
                    "template_name": template_name,
                    "version": version,
                    "status": "active",
                    "config": active_config,
                }
                if template_name == DECLARATIVE_WORKFLOW:
                    self.repository.add_capability_build_event(
                        job_id,
                        "hot_load",
                        "completed",
                        {"capability_name": capability_name, "version": version},
                    )
                if template_name == SCHEDULED_VOICE_NOTIFICATION:
                    self.scheduler.start()
                    self.repository.add_capability_build_event(
                        job_id,
                        "hot_load",
                        "completed",
                        {
                            "capability_name": capability_name,
                            "version": version,
                            "template_name": template_name,
                        },
                    )
                if initial:
                    scheduled_event_id = self.scheduler.schedule(
                        str(initial["user_id"]),
                        str(initial["title"]),
                        str(initial["schedule"]),
                        str(initial["reminder_id"]),
                        float(initial["base_time"]),
                    )
                    run_at, repeat_seconds = parse_schedule(
                        str(initial["schedule"]), float(initial["base_time"])
                    )
                    self.repository.add_capability_build_event(
                        job_id,
                        "schedule_created",
                        "completed",
                        {
                            "scheduled_event_id": scheduled_event_id,
                            "title": str(initial["title"]),
                            "schedule": str(initial["schedule"]),
                            "run_at": run_at,
                            "repeat_seconds": repeat_seconds,
                        },
                    )
                self.repository.update_capability_job(job_id, "completed")
                self.notifications.publish(
                    user_id,
                    self._success_message(template_name, active_config),
                    "capability_created",
                )
            except Exception as exc:
                if template_name == DECLARATIVE_WORKFLOW:
                    self.repository.add_capability_build_event(
                        job_id, "pipeline", "failed", {"error": str(exc)}
                    )
                self.repository.update_capability_job(job_id, "failed", str(exc))
                self.notifications.publish(
                    user_id,
                    f"您刚才需要的新功能没有创建成功：{exc}。我已经保留了失败记录。",
                    "capability_creation_failed",
                )
            finally:
                self._jobs.task_done()

    @classmethod
    def _validate_spec(
        cls,
        capability_name: str,
        template_name: str,
        config: dict[str, Any],
    ) -> None:
        if template_name not in cls.ALLOWED_TEMPLATES:
            raise CapabilityValidationError("该功能不在安全能力模板允许列表中")
        forbidden_keys = {"code", "command", "shell", "url", "secret", "api_key", "file_path"}
        if forbidden_keys.intersection(_nested_keys(config)):
            raise CapabilityValidationError("能力配置包含禁止字段")
        if template_name == SCHEDULED_VOICE_NOTIFICATION:
            if capability_name != ACTIVE_HEALTH_REMINDER:
                raise CapabilityValidationError("能力名称与模板不匹配")
            return
        if template_name == DECLARATIVE_WORKFLOW:
            if capability_name != ACTIVE_HEALTH_REMINDER and not capability_name.startswith("skill_"):
                raise CapabilityValidationError("声明式技能名称无效")
            workflow = config.get("workflow")
            if not isinstance(workflow, dict):
                raise CapabilityValidationError("声明式技能缺少工作流")
            return
        expected_prefix = "checklist_" if template_name == CONVERSATION_CHECKLIST else "counter_"
        if not capability_name.startswith(expected_prefix):
            raise CapabilityValidationError("能力实例名称与模板不匹配")
        label = str(config.get("label", "")).strip()
        if not re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9_-]{1,20}", label):
            raise CapabilityValidationError("能力标签不符合安全要求")

    @staticmethod
    def _activation_config(template_name: str, config: dict[str, Any]) -> dict[str, Any]:
        if template_name == SCHEDULED_VOICE_NOTIFICATION:
            return {
                "scope": "notification_only",
                "kind": "reminder",
                "understanding": "dialogue_model",
                "schedule_validation": "deterministic",
            }
        if template_name == CONVERSATION_CHECKLIST:
            return {"scope": "conversation_state", "kind": "checklist", "label": str(config["label"])}
        if template_name == DAILY_COUNTER:
            return {
            "scope": "conversation_state",
            "kind": "daily_counter",
            "label": str(config["label"]),
            "unit": str(config.get("unit", "次")),
            }
        return {
            "scope": "restricted_workflow",
            "kind": "declarative_workflow",
            "requirement": str(config.get("requirement", "")),
            "required_tools": list(config.get("required_tools", [])),
            "capability_plan": dict(config.get("capability_plan", {})),
            "workflow": dict(config["workflow"]),
            "sandbox": dict(config.get("sandbox", {})),
            "dialogue_simulation": dict(config.get("dialogue_simulation", {})),
        }

    @staticmethod
    def _success_message(template_name: str, config: dict[str, Any]) -> str:
        if template_name == SCHEDULED_VOICE_NOTIFICATION:
            return "好啦，主动提醒能力已经准备好了。以后您把时间和事情告诉我，我会按约定提醒您。"
        label = str(config.get("label") or config.get("workflow", {}).get("title") or "新功能")
        return f"您刚才需要的“{label}”功能已经创建好了，不用重启，现在就可以使用。"

    def _build_scheduled_skill(self, job_id: str, config: dict[str, Any]) -> dict[str, Any]:
        initial = dict(config.get("initial_event", {}))
        title = str(initial.get("title") or "")
        schedule = str(initial.get("schedule") or "")
        base_time = float(initial.get("base_time") or time.time())
        self.repository.add_capability_build_event(
            job_id,
            "understand_reminder",
            "completed",
            {
                "source": "dialogue_model_reminder_understanding",
                "title": title,
                "schedule": schedule,
                "raw_request": str(initial.get("raw_request") or ""),
                "raw_request_saved_for_audit": bool(initial.get("raw_request")),
            },
        )
        run_at, repeat_seconds = parse_schedule(schedule, base_time)
        self.repository.add_capability_build_event(
            job_id,
            "validate_reminder_time",
            "completed",
            {
                "validation": "deterministic",
                "tool_execution": False,
                "title": title,
                "schedule": schedule,
                "run_at": run_at,
                "repeat_seconds": repeat_seconds,
            },
        )
        return dict(config)

    def _build_declarative_workflow(self, job_id: str, config: dict[str, Any]) -> dict[str, Any]:
        requirement = str(config.get("requirement", ""))
        original_requirement = str(config.get("original_requirement") or requirement)
        initial = dict(config.get("initial_event") or {})
        if initial:
            title = str(initial.get("title") or "")
            schedule = str(initial.get("schedule") or "")
            base_time = float(initial.get("base_time") or time.time())
            self.repository.add_capability_build_event(
                job_id,
                "understand_reminder",
                "completed",
                {
                    "source": "dialogue_model_reminder_understanding",
                    "title": title,
                    "schedule": schedule,
                    "raw_request": str(initial.get("raw_request") or original_requirement),
                    "raw_request_saved_for_audit": True,
                },
            )
            run_at, repeat_seconds = parse_schedule(schedule, base_time)
            self.repository.add_capability_build_event(
                job_id,
                "validate_reminder_time",
                "completed",
                {
                    "validation": "deterministic",
                    "tool_execution": False,
                    "title": title,
                    "schedule": schedule,
                    "run_at": run_at,
                    "repeat_seconds": repeat_seconds,
                },
            )
        required_tools = list(config.get("required_tools") or self.discover_registered_tools(requirement))
        config["required_tools"] = required_tools
        self.repository.add_capability_build_event(
            job_id,
            "analyze_requirement",
            "completed",
            {
                "requirement": original_requirement,
                "synthesis_requirement": requirement,
            },
        )
        self.repository.add_capability_build_event(
            job_id,
            "search_tools",
            "completed",
            {
                "available_tools": self.registry.catalog() if self.registry else [],
                "required_tools": required_tools,
            },
        )
        existing = config.get("existing_workflow")
        feedback = str(config.get("feedback") or "") or None
        tool_contract_fast_path = bool(required_tools) and not config.get("feedback")
        attempts: list[dict[str, Any]] = []
        last_error: Exception | None = None
        last_validated_plan: dict[str, Any] | None = None
        last_validated_workflow: dict[str, Any] | None = None
        last_validated_sandbox: dict[str, Any] | None = None
        last_validated_simulation: dict[str, Any] | None = None
        last_validated_attempt: int | None = None
        experience_revision_used = False

        def preserve_runtime_context(payload: dict[str, Any]) -> dict[str, Any]:
            for key in ("original_requirement", "initial_event"):
                if key in config:
                    payload[key] = copy.deepcopy(config[key])
            return payload

        for attempt in range(1, 4):
            planned_workflow = self.workflow_synthesizer.synthesize(
                requirement,
                existing_workflow=existing,
                feedback=feedback,
                required_tools=required_tools,
            )
            capability_plan = planned_workflow.plan
            workflow = planned_workflow.workflow
            self.repository.add_capability_build_event(
                job_id,
                "synthesize_workflow",
                "completed",
                {
                    "attempt": attempt,
                    "title": workflow.get("title"),
                    "capability_plan": capability_plan,
                    "workflow": workflow,
                },
            )
            validation_report: dict[str, Any] = {
                "passed": False,
                "attempt": attempt,
                "capability_plan": {},
                "sandbox": {},
                "security": {},
                "dialogue_simulation": {},
            }
            validation_stage = "security_scan"
            try:
                self.workflow_scanner.validate(workflow)
                validation_stage = "plan_workflow_validation"
                plan_report = self.workflow_scanner.validate_plan(
                    capability_plan,
                    workflow,
                    required_tools,
                )
                validation_report["capability_plan"] = plan_report
                self.repository.add_capability_build_event(
                    job_id,
                    "plan_workflow_validation",
                    "completed",
                    {"attempt": attempt, **plan_report},
                )
                validation_report["security"] = {
                    "permissions": workflow.get("permissions", []),
                    "forbidden_fields": "none",
                }
                validation_stage = "sandbox_test"
                sandbox = WorkflowSandbox.dry_run(workflow)
                validation_report["sandbox"] = sandbox
                self.repository.add_capability_build_event(
                    job_id,
                    "sandbox_test",
                    "completed",
                    {"attempt": attempt, **sandbox},
                )
                validation_stage = "dialogue_simulation"
                simulation = WorkflowSandbox.simulate_dialogue(
                    workflow,
                    requirement,
                    required_tools,
                    self.tool_catalog,
                )
                validation_report["dialogue_simulation"] = simulation
                self.repository.add_capability_build_event(
                    job_id,
                    "dialogue_simulation",
                    "completed",
                    {"attempt": attempt, **simulation},
                )
                validation_stage = "permission_security_scan"
                self.workflow_scanner.validate(workflow)
                self.workflow_scanner.validate_plan(capability_plan, workflow, required_tools)
                validation_report["passed"] = True
                self.repository.add_capability_build_event(
                    job_id,
                    "permission_security_scan",
                    "completed",
                    {"attempt": attempt, **validation_report["security"]},
                )
                last_validated_plan = copy.deepcopy(capability_plan)
                last_validated_workflow = copy.deepcopy(workflow)
                last_validated_sandbox = copy.deepcopy(sandbox)
                last_validated_simulation = copy.deepcopy(simulation)
                last_validated_attempt = attempt
                last_error = None
            except Exception as exc:
                last_error = exc
                validation_report["error"] = str(exc)
                if validation_stage == "plan_workflow_validation":
                    self.repository.add_capability_build_event(
                        job_id,
                        "plan_workflow_validation",
                        "failed",
                        {"attempt": attempt, "error": str(exc)},
                    )
                if validation_stage == "dialogue_simulation":
                    self.repository.add_capability_build_event(
                        job_id,
                        "dialogue_simulation",
                        "failed",
                        {"attempt": attempt, "error": str(exc)},
                    )
                self.repository.add_capability_build_event(
                    job_id,
                    "candidate_validation",
                    "failed",
                    {"attempt": attempt, "error": str(exc)},
                )

            if tool_contract_fast_path:
                review = {
                    "passed": False,
                    "blocking": False,
                    "status": "deferred" if validation_report.get("passed") else "skipped",
                    "deterministic_validation_passed": bool(validation_report.get("passed")),
                    "issues": [],
                    "revision_feedback": "",
                    "reason": (
                        "registered_tool_contract_fast_path"
                        if validation_report.get("passed")
                        else "deterministic_validation_failed"
                    ),
                    "review_on": "user_feedback_or_later_version",
                }
            else:
                review = self.workflow_reviewer.review(
                    requirement,
                    workflow,
                    validation_report,
                    attempt,
                )
            attempts.append({
                "attempt": attempt,
                "capability_plan": capability_plan,
                "validation": validation_report,
                "review": review,
            })
            review_status = "completed" if review.get("passed") and not tool_contract_fast_path else str(
                review.get("status") or "failed"
            )
            self.repository.add_capability_build_event(
                job_id,
                "model_quality_review",
                review_status,
                {"attempt": attempt, **review},
            )
            if tool_contract_fast_path and validation_report.get("passed"):
                self.repository.add_capability_build_event(
                    job_id,
                    "hot_load",
                    "ready",
                    {
                        "workflow_schema_version": workflow.get("schema_version"),
                        "candidate_attempt": attempt,
                        "activation_basis": "registered_tool_contract_validated",
                    },
                )
                return preserve_runtime_context({
                    "requirement": requirement,
                    "required_tools": required_tools,
                    "capability_plan": capability_plan,
                    "workflow": workflow,
                    "sandbox": validation_report["sandbox"],
                    "dialogue_simulation": validation_report["dialogue_simulation"],
                    "feedback": config.get("feedback"),
                    "evolution": {
                        "attempt_count": attempt,
                        "model_review_status": "deferred",
                        "quality_review_deferred": True,
                        "activation_basis": "registered_tool_contract_validated",
                        "attempts": attempts,
                    },
                })
            review_available = review.get("status") in {"completed", "invalid"}
            demo_review_override = bool(
                self.demo_relaxed_skill_review
                and validation_report.get("passed")
                and review_available
                and not review.get("passed")
            )
            if validation_report.get("passed") and (
                review.get("passed") or not review_available or demo_review_override
            ):
                if demo_review_override:
                    self.repository.add_capability_build_event(
                        job_id,
                        "demo_quality_gate_override",
                        "completed",
                        {
                            "scope": "model_quality_review_only",
                            "local_schema_sandbox_permission_scan": "passed",
                            "model_review_status": review.get("status"),
                        },
                    )
                self.repository.add_capability_build_event(
                    job_id,
                    "hot_load",
                    "ready",
                    {
                        "workflow_schema_version": workflow.get("schema_version"),
                        "candidate_attempt": attempt,
                    },
                )
                return preserve_runtime_context({
                    "requirement": requirement,
                    "required_tools": required_tools,
                    "capability_plan": capability_plan,
                    "workflow": workflow,
                    "sandbox": validation_report["sandbox"],
                    "dialogue_simulation": validation_report["dialogue_simulation"],
                    "feedback": config.get("feedback"),
                    "evolution": {
                        "attempt_count": attempt,
                        "model_review_status": review.get("status"),
                        "demo_relaxed_quality_gate": demo_review_override,
                        "attempts": attempts,
                    },
                })

            experience_feedback = str(review.get("revision_feedback") or "").strip()
            if not experience_feedback:
                issues = [str(item) for item in review.get("issues", []) if str(item).strip()]
                if issues:
                    experience_feedback = "；".join(issues)
            next_feedback = experience_feedback
            if last_error is not None:
                error_text = str(last_error)
                repair_rules = [
                    "必须先修复平台确定性验证错误，不能用体验建议覆盖、绕过或弱化它",
                    "工作流总路由为1到8条，每个match短语列表最多12条",
                    "match只是普通模型语义选择的少量提示，不得枚举时间词、事项词和同义词",
                    "合并执行行为相同的路由，优先最小充分设计",
                ]
                if "自然追问路径" in error_text:
                    repair_rules.append(
                        "保留使用动态$参数的工具执行路由，并增加一条不调用工具、只自然追问缺失信息的路由"
                    )
                if "触发短语配置无效" in error_text:
                    repair_rules.append("把每组代表性触发短语缩减到1至3个，不要扩大词表")
                if "路由数量无效" in error_text:
                    repair_rules.append("删除按同义词复制的分支；每个必需工具通常一条执行路由即可")
                deterministic_feedback = (
                    f"平台确定性验证错误：{error_text}。"
                    + "；".join(repair_rules)
                    + "。"
                )
                next_feedback = deterministic_feedback
                if experience_feedback:
                    next_feedback += f"体验复核补充建议：{experience_feedback}"
            should_revise = bool(
                attempt < 3
                and next_feedback
                and (
                    not validation_report.get("passed")
                    or review.get("blocking")
                )
            )
            if validation_report.get("passed") and review.get("blocking") and should_revise:
                if experience_revision_used:
                    should_revise = False
                else:
                    experience_revision_used = True
            if last_validated_workflow is not None and not validation_report.get("passed"):
                should_revise = False
            if should_revise:
                self.repository.add_capability_build_event(
                    job_id,
                    "candidate_revision",
                    "requested",
                    {"attempt": attempt, "revision_feedback": next_feedback},
                )
                existing = workflow
                feedback = next_feedback
                continue
            if last_error is not None:
                if (
                    last_validated_plan is not None
                    and
                    last_validated_workflow is not None
                    and last_validated_sandbox is not None
                    and last_validated_attempt is not None
                ):
                    self.repository.add_capability_build_event(
                        job_id,
                        "candidate_revision_fallback",
                        "completed",
                        {
                            "failed_attempt": attempt,
                            "activated_attempt": last_validated_attempt,
                            "error": str(last_error),
                        },
                    )
                    self.repository.add_capability_build_event(
                        job_id,
                        "model_quality_advisory",
                        "completed",
                        {
                            "attempt": attempt,
                            "issues": review.get("issues", []),
                            "revision_feedback": next_feedback,
                            "activation_basis": "last_fully_validated_candidate_after_revision_failure",
                        },
                    )
                    self.repository.add_capability_build_event(
                        job_id,
                        "hot_load",
                        "ready",
                        {
                            "workflow_schema_version": last_validated_workflow.get("schema_version"),
                            "candidate_attempt": last_validated_attempt,
                        },
                    )
                    return preserve_runtime_context({
                        "requirement": requirement,
                        "required_tools": required_tools,
                        "capability_plan": last_validated_plan,
                        "workflow": last_validated_workflow,
                        "sandbox": last_validated_sandbox,
                        "dialogue_simulation": last_validated_simulation or {},
                        "feedback": config.get("feedback"),
                        "evolution": {
                            "attempt_count": attempt,
                            "activated_attempt": last_validated_attempt,
                            "model_review_status": review.get("status"),
                            "quality_advisory": True,
                            "revision_failure_recovered": True,
                            "attempts": attempts,
                        },
                    })
                raise last_error
            if validation_report.get("passed"):
                self.repository.add_capability_build_event(
                    job_id,
                    "model_quality_advisory",
                    "completed",
                    {
                        "attempt": attempt,
                        "issues": review.get("issues", []),
                        "revision_feedback": next_feedback,
                        "activation_basis": "schema_sandbox_permission_passed_with_experience_advisory",
                    },
                )
                self.repository.add_capability_build_event(
                    job_id,
                    "hot_load",
                    "ready",
                    {
                        "workflow_schema_version": workflow.get("schema_version"),
                        "candidate_attempt": attempt,
                    },
                )
                return preserve_runtime_context({
                    "requirement": requirement,
                    "required_tools": required_tools,
                    "capability_plan": capability_plan,
                    "workflow": workflow,
                    "sandbox": validation_report["sandbox"],
                    "dialogue_simulation": validation_report["dialogue_simulation"],
                    "feedback": config.get("feedback"),
                    "evolution": {
                        "attempt_count": attempt,
                        "model_review_status": review.get("status"),
                        "quality_advisory": True,
                        "attempts": attempts,
                    },
                })
            raise CapabilityValidationError("技能候选没有通过结构、沙箱或权限验证")
        raise CapabilityValidationError("技能候选达到最大修订次数后仍未通过")

    def _record_usage(self, user_id: str, result: CapabilityDialogueResult) -> None:
        active = self._active.get(result.capability_name, {})
        self.repository.add_capability_usage(
            user_id,
            result.capability_name,
            int(active.get("version", 1)),
            result.action,
            True,
            result.data,
        )
        self.repository.upsert_capability_state(
            user_id, "__capability_runtime__", "last_capability", result.capability_name
        )

    def _handle_capability_feedback(self, user_id: str, text: str) -> CapabilityDialogueResult | None:
        feedback_words = ("这个功能很好用", "这个功能好用", "这个功能不好用", "这个功能有问题", "这个功能需要改")
        if not any(word in text for word in feedback_words):
            return None
        capability_name = self.repository.get_capability_state(
            user_id, "__capability_runtime__", "last_capability"
        )
        active = self._active.get(str(capability_name), {})
        if not active:
            return CapabilityDialogueResult(
                answer="我还不能确定您评价的是哪个功能，您可以说一下功能名称。",
                capability_name="unknown",
                template_name=DECLARATIVE_WORKFLOW,
                action="feedback_unresolved",
                data={"feedback": text},
            )
        version = int(active.get("version", 1))
        self.repository.add_capability_usage(
            user_id, str(capability_name), version, "user_feedback", True, {}, text
        )
        negative = any(word in text for word in ("不好用", "有问题", "需要改"))
        if negative and active.get("template_name") == DECLARATIVE_WORKFLOW:
            config = dict(active.get("config", {}))
            job_id = self.request_unknown_capability(
                user_id=user_id,
                requirement=str(config.get("requirement", "改进已有功能")),
                capability_name=str(capability_name),
                existing_workflow=dict(config.get("workflow", {})),
                feedback=text,
                required_tools=list(config.get("required_tools", [])),
            )
            return CapabilityDialogueResult(
                answer="您的意见我记下了。我会在后台生成一个改进版本，重新测试和安全检查；通过后自动切换，结果会用语音告诉您。",
                capability_name=str(capability_name),
                template_name=DECLARATIVE_WORKFLOW,
                action="revision_building",
                data={"feedback": text, "current_version": version},
                job_id=job_id,
            )
        return CapabilityDialogueResult(
            answer="谢谢您告诉我，这次使用反馈已经记下了，后续评估能力版本时会作为依据。",
            capability_name=str(capability_name),
            template_name=str(active.get("template_name", "")),
            action="feedback_recorded",
            data={"feedback": text, "version": version},
        )

    @staticmethod
    def _looks_like_unknown_capability_request(text: str) -> bool:
        action = any(word in text for word in ("创建", "增加", "新增", "开发", "实现", "加一个", "做一个"))
        target = any(word in text for word in ("功能", "能力", "本领", "工作流"))
        return action and target

    @staticmethod
    def _instance_name(template_name: str, label: str) -> str:
        prefix = "checklist" if template_name == CONVERSATION_CHECKLIST else "counter"
        digest = hashlib.sha256(f"{template_name}:{label}".encode("utf-8")).hexdigest()[:12]
        return f"{prefix}_{digest}"

    @staticmethod
    def _detect_safe_proposal(text: str) -> tuple[str, str, dict[str, Any]] | None:
        checklist = re.search(
            r"(?:创建|建立|新建|做|弄|增加|想要)(?:一个)?([\u4e00-\u9fa5A-Za-z0-9]{1,12}?)(?:清单|列表)",
            text,
        )
        if checklist:
            label = checklist.group(1).strip().removeprefix("一个")
            return CONVERSATION_CHECKLIST, label, {"label": label}
        counter = re.search(
            r"(?:以后)?(?:请)?帮我(?:统计|记录)(?:每天|今日|今天)?([\u4e00-\u9fa5A-Za-z0-9]{1,12}?)(?:的)?(?:次数|计数)",
            text,
        )
        if counter:
            label = counter.group(1).strip()
            return DAILY_COUNTER, label, {"label": label, "unit": "次"}
        return None

    def _handle_checklist(
        self,
        user_id: str,
        capability_name: str,
        config: dict[str, Any],
        text: str,
    ) -> CapabilityDialogueResult | None:
        label = str(config.get("label", ""))
        if label not in text or not any(word in text for word in ("清单", "列表")):
            return None
        items = list(self.repository.get_capability_state(user_id, capability_name, "items", []))
        add = re.search(rf"(?:把)?(.{{1,30}}?)(?:加入|加到|放进){re.escape(label)}(?:清单|列表)", text)
        if not add:
            add = re.search(rf"{re.escape(label)}(?:清单|列表)(?:里)?(?:加上|加入|添加|记上)(.{{1,30}})", text)
        if add:
            item = add.group(1).strip(" ，。把") if add.lastindex else ""
            if item and not any(str(entry.get("text")) == item for entry in items):
                items.append({"text": item, "done": False})
                self.repository.upsert_capability_state(user_id, capability_name, "items", items)
            return CapabilityDialogueResult(
                answer=f"好的，我把“{item}”加进{label}清单了。",
                capability_name=capability_name,
                template_name=CONVERSATION_CHECKLIST,
                action="add_item",
                data={"label": label, "item": item, "items": items},
            )
        if any(word in text for word in ("看看", "查看", "列出", "还有", "什么")):
            pending = [str(item.get("text")) for item in items if not item.get("done")]
            answer = f"{label}清单里还有：" + "、".join(pending) + "。" if pending else f"{label}清单现在是空的。"
            return CapabilityDialogueResult(
                answer=answer,
                capability_name=capability_name,
                template_name=CONVERSATION_CHECKLIST,
                action="list_items",
                data={"label": label, "pending": pending, "items": items},
            )
        return None

    def _handle_counter(
        self,
        user_id: str,
        capability_name: str,
        config: dict[str, Any],
        text: str,
    ) -> CapabilityDialogueResult | None:
        label = str(config.get("label", ""))
        if not _label_matches(label, text):
            return None
        state_key = datetime.now().strftime("%Y-%m-%d")
        current = int(self.repository.get_capability_state(user_id, capability_name, state_key, 0))
        if any(word in text for word in ("几次", "多少次", "几杯", "多少杯", "统计结果", "总共")):
            return CapabilityDialogueResult(
                answer=f"今天的{label}记录是{current}次。",
                capability_name=capability_name,
                template_name=DAILY_COUNTER,
                action="query_count",
                data={"label": label, "date": state_key, "count": current},
            )
        amount = _extract_count_amount(text)
        if amount is None:
            return None
        current += amount
        self.repository.upsert_capability_state(user_id, capability_name, state_key, current)
        return CapabilityDialogueResult(
            answer=f"好的，这次{label}我记下了，今天一共{current}次。",
            capability_name=capability_name,
            template_name=DAILY_COUNTER,
            action="increment",
            data={"label": label, "date": state_key, "increment": amount, "count": current},
        )


def parse_schedule(schedule: str, base_time: float) -> tuple[float, float | None]:
    try:
        return _parse_schedule(schedule, base_time)
    except ScheduleValidationError as exc:
        raise CapabilityValidationError(str(exc)) from exc


def _nested_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        keys = {str(key) for key in value}
        for child in value.values():
            keys.update(_nested_keys(child))
        return keys
    if isinstance(value, list):
        keys: set[str] = set()
        for child in value:
            keys.update(_nested_keys(child))
        return keys
    return set()


def _label_matches(label: str, text: str) -> bool:
    if label in text:
        return True
    # “喝水”与“喝了一杯水”在自然口语中并不连续。
    position = -1
    for char in label:
        position = text.find(char, position + 1)
        if position < 0:
            return False
    return bool(label)


def _extract_count_amount(text: str) -> int | None:
    digit = re.search(r"(\d{1,2})\s*(?:次|杯|个)", text)
    if digit:
        return max(1, min(int(digit.group(1)), 50))
    chinese = re.search(r"([一二两三四五六七八九十])\s*(?:次|杯|个)", text)
    if chinese:
        values = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        return values[chinese.group(1)]
    if any(word in text for word in ("加一", "记一次", "刚", "又", "已经")):
        return 1
    return None
