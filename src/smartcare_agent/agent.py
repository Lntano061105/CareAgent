from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from .capabilities import ACTIVE_HEALTH_REMINDER, HotCapabilityManager
from .care import ProactiveCareService
from .config import Settings, load_settings
from .evolution import EvolutionEngine, SelfEvaluator
from .memory import MemoryManager
from .metrics import MetricPipeline
from .model_gateway import NullTextModel, OpenAICompatibleModel, TextModel
from .models import AgentRequest, AgentResult, Intent, RiskLevel, ToolCall, ToolResult
from .planner import IntentClassifier, RuleBasedPlanner
from .reminder_interpreter import ReminderInterpreter
from .responder import ResponseGenerator
from .safety import SafetyTriage
from .skill_runtime import DECLARATIVE_WORKFLOW
from .speech import VoiceOutput
from .storage import HealthRepository
from .tools import ToolContext, ToolRegistry, create_health_tool_registry


class CareAgent:
    """Single-agent loop: triage -> memory -> plan -> tools -> answer -> learn."""

    def __init__(
        self,
        settings: Settings,
        repository: HealthRepository,
        registry: ToolRegistry,
        model: TextModel | None = None,
        voice_output: VoiceOutput | None = None,
        skill_model: TextModel | None = None,
    ):
        self.settings = settings
        self.repository = repository
        self.registry = registry
        self.metric_pipeline = MetricPipeline()
        self.memory = MemoryManager(repository)
        self.safety = SafetyTriage()
        self.classifier = IntentClassifier(self.metric_pipeline)
        active_model = model or NullTextModel()
        self.responder = ResponseGenerator(
            active_model,
            enable_tool_polish=settings.tool_response_polish,
        )
        self.evolution = EvolutionEngine(repository, settings, SelfEvaluator())
        self.proactive_care = ProactiveCareService(repository, settings)
        self.capabilities = HotCapabilityManager(
            repository,
            voice_output,
            model=skill_model or active_model,
            dialogue_model=active_model,
            registry=registry,
            metric_pipeline=self.metric_pipeline,
            demo_relaxed_skill_review=settings.demo_relaxed_skill_review,
        )
        self.reminder_interpreter = ReminderInterpreter(active_model)
        self.planner = RuleBasedPlanner(
            repository,
            registry,
            self.reminder_interpreter,
        )

    def run(
        self,
        request: AgentRequest,
        progress_callback: Callable[[str, str], None] | None = None,
    ) -> AgentResult:
        started = time.perf_counter()
        request.session_id = self.repository.ensure_session(
            request.user_id,
            request.session_id,
            request.source,
            started_at=request.timestamp,
        )
        safety = self.safety.check(request.text)
        if safety.is_emergency:
            self.memory.begin_turn(request)
            result = AgentResult(
                answer=safety.response or SafetyTriage.EMERGENCY_RESPONSE,
                intent=Intent.RISK_SCREENING,
                risk_level=RiskLevel.EMERGENCY,
                session_id=request.session_id,
                request_id=request.request_id,
            )
            return self._finalize(request, result, started)

        # Capture prior memory before making the newly received user turn visible.
        # This preserves the real receipt timestamp without duplicating the current
        # request inside the model's conversation-history block.
        context = self.memory.build_context(request)
        self.memory.begin_turn(request)
        intent = self.classifier.classify(request.text)
        preplanned = None
        dynamic = None
        if intent == Intent.REMINDER and self.capabilities.is_active(ACTIVE_HEALTH_REMINDER):
            preplanned = self.planner.plan(request, intent)
            if preplanned.direct_answer:
                result = AgentResult(
                    answer=preplanned.direct_answer,
                    intent=intent,
                    status="completed",
                    session_id=request.session_id,
                    request_id=request.request_id,
                )
                return self._finalize(request, result, started)
            reminder_call = next(
                (call for call in preplanned.steps if call.name == "set_health_reminder"),
                None,
            )
            if reminder_call is not None:
                dynamic = self.capabilities.execute_registered_tool_capability(
                    request.user_id,
                    ACTIVE_HEALTH_REMINDER,
                    "set_health_reminder",
                    request.text,
                    reminder_call.arguments,
                    request.source,
                )
        if dynamic is None and preplanned is None:
            dynamic = self.capabilities.handle_dialogue(
                request.user_id,
                request.text,
                source=request.source,
                session_id=request.session_id,
            )
        if dynamic:
            if dynamic.job_id:
                label = str(dynamic.data.get("label") or "这项新功能")
                self._emit_progress(
                    progress_callback,
                    f"好的，我先帮您准备“{label}”。这可能需要一点时间，完成或失败我都会告诉您。",
                    "capability_building",
                )
                if self._defer_long_capability_wait(request, dynamic.template_name):
                    dynamic.data["capability_job_status"] = "pending"
                    dynamic.data["background_continuation"] = True
                    dynamic.answer = (
                        f"好的，我已经开始准备“{label}”了。您不用一直等在这里，"
                        "我会在后台继续完成；成功或没有成功，都会再告诉您。"
                    )
                else:
                    dynamic.answer = self._wait_for_capability_result(dynamic)
                    job = self.repository.get_capability_job(dynamic.job_id)
                    if (
                        job
                        and job.get("status") == "completed"
                        and dynamic.data.get("auto_detected_gap")
                    ):
                        executed = self.capabilities.execute_declarative_capability(
                            request.user_id,
                            dynamic.capability_name,
                            request.text,
                            request.source,
                            session_id=request.session_id,
                        )
                        if executed:
                            executed.data.update({
                                "created_now": True,
                                "capability_job_id": dynamic.job_id,
                                "requested_tools": dynamic.data.get("requested_tools", []),
                            })
                            executed.job_id = dynamic.job_id
                            dynamic = executed
            if dynamic.evidence:
                self._handle_tool_capability_requirements(
                    request,
                    dynamic.evidence,
                    progress_callback,
                )
            dynamic_intent = intent
            if any(item.tool_name == "get_current_weather" for item in dynamic.evidence):
                dynamic_intent = Intent.WEATHER
            dynamic_answer = dynamic.answer
            if dynamic.evidence:
                resolved_context = dynamic.data.get("resolved_pending_dialogue")
                if isinstance(resolved_context, dict):
                    request.metadata["resolved_task_context"] = resolved_context
                dynamic_answer = self.responder.generate(
                    request,
                    dynamic_intent,
                    dynamic.evidence,
                    context,
                )
            runtime_evidence = ToolResult(
                tool_name="dynamic_capability_runtime",
                success=all(item.success for item in dynamic.evidence) if dynamic.evidence else True,
                data={
                    "capability_name": dynamic.capability_name,
                    "template_name": dynamic.template_name,
                    "action": dynamic.action,
                    **dynamic.data,
                },
            )
            result = AgentResult(
                answer=dynamic_answer,
                intent=dynamic_intent if dynamic.evidence else Intent.GENERAL_CHAT,
                status=(
                    "processing"
                    if dynamic.data.get("capability_job_status") == "pending"
                    else "completed"
                    if all(item.success for item in dynamic.evidence)
                    else "failed"
                ),
                tool_calls=[ToolCall("dynamic_capability_runtime", {
                    "capability_name": dynamic.capability_name,
                    "template_name": dynamic.template_name,
                    "action": dynamic.action,
                }), *dynamic.tool_calls],
                evidence=[*dynamic.evidence, runtime_evidence],
                memory_updates={"capability_job_id": dynamic.job_id} if dynamic.job_id else {},
                session_id=request.session_id,
                request_id=request.request_id,
            )
            return self._finalize(request, result, started)

        plan = preplanned or self.planner.plan(request, intent)
        if plan.direct_answer:
            result = AgentResult(
                answer=plan.direct_answer,
                intent=intent,
                status="completed",
                session_id=request.session_id,
                request_id=request.request_id,
            )
            return self._finalize(request, result, started)
        calls = plan.steps[: self.settings.max_tool_calls]
        tool_context = ToolContext(request, self.repository, self.metric_pipeline)
        evidence = [self.registry.execute(call, tool_context) for call in calls]
        self._handle_tool_capability_requirements(request, evidence, progress_callback)
        status = "completed" if all(item.success for item in evidence) else "failed"
        answer = self.responder.generate(request, intent, evidence, context)
        result = AgentResult(
            answer=answer,
            intent=intent,
            status=status,
            tool_calls=calls,
            evidence=evidence,
            session_id=request.session_id,
            request_id=request.request_id,
        )
        capability_job = self._request_missing_capability_if_needed(request, result)
        if capability_job:
            result.memory_updates["capability_job_id"] = capability_job
            requested_job = self.repository.get_capability_job(capability_job)
            requested_capability = str(
                requested_job.get("capability_name") if requested_job else ""
            )
            if requested_capability:
                self.capabilities.remember_pending_capability_request(
                    request.user_id,
                    requested_capability,
                    request.text,
                    session_id=request.session_id,
                )
            self._emit_progress(
                progress_callback,
                "这件事需要补充一项新能力。我已经开始准备了，成功或失败都会明确告诉您。",
                "capability_building",
            )
            if self._defer_long_capability_wait(request, DECLARATIVE_WORKFLOW):
                result.status = "processing"
                result.answer += (
                    " 我也已经开始在后台准备缺少的能力。您不用一直等着，"
                    "准备成功或遇到问题，我都会再告诉您。"
                )
            else:
                job = self.capabilities.wait_for_job(capability_job)
                delivery = "已通过语音通知您" if self.capabilities.has_voice_output else "已进入通知队列"
                if job and job.get("status") == "completed":
                    capability_name = str(job.get("capability_name") or requested_capability)
                    executed = self.capabilities.execute_declarative_capability(
                        request.user_id,
                        capability_name,
                        request.text,
                        request.source,
                        session_id=request.session_id,
                    )
                    if executed:
                        resolved_context = executed.data.get("resolved_pending_dialogue")
                        if isinstance(resolved_context, dict):
                            request.metadata["resolved_task_context"] = resolved_context
                        executed_intent = intent
                        if any(
                            item.tool_name == "get_current_weather"
                            for item in executed.evidence
                        ):
                            executed_intent = Intent.WEATHER
                        result.answer = (
                            self.responder.generate(
                                request,
                                executed_intent,
                                executed.evidence,
                                context,
                            )
                            if executed.evidence
                            else executed.answer
                        )
                        runtime_evidence = ToolResult(
                            tool_name="dynamic_capability_runtime",
                            success=(
                                all(item.success for item in executed.evidence)
                                if executed.evidence
                                else True
                            ),
                            data={
                                "capability_name": capability_name,
                                "template_name": executed.template_name,
                                "action": executed.action,
                                "created_now": True,
                                "capability_job_id": capability_job,
                                **executed.data,
                            },
                        )
                        result.intent = executed_intent
                        result.status = (
                            "completed"
                            if all(item.success for item in executed.evidence)
                            else "failed"
                        )
                        result.tool_calls = [
                            ToolCall("dynamic_capability_runtime", {
                                "capability_name": capability_name,
                                "template_name": executed.template_name,
                                "action": executed.action,
                            }),
                            *executed.tool_calls,
                        ]
                        result.evidence = [*executed.evidence, runtime_evidence]
                    else:
                        result.answer += (
                            " 我已经把缺少的能力创建好了，现在可以继续使用；"
                            f"创建结果{delivery}。"
                        )
                elif job and job.get("status") == "failed":
                    reason = str(job.get("error") or "没有通过安全验证")
                    result.answer += f" 我尝试补充这个能力，但没有创建成功：{reason}。失败结果已经记录并{delivery}。"
                else:
                    result.answer += " 能力创建任务没有留下可确认的最终结果；异常已经记录，请稍后重试。"
        return self._finalize(request, result, started)

    def check_proactive_care(self, user_id: str = "default") -> str | None:
        return self.proactive_care.generate(user_id)

    def request_capability_extension(
        self,
        user_id: str,
        requirement: str,
        capability_name: str,
        template_name: str,
        config: dict | None = None,
    ) -> str:
        return self.capabilities.request_capability(
            user_id, requirement, capability_name, template_name, config
        )

    def get_notifications(self, user_id: str = "default", limit: int = 50) -> list[dict]:
        return self.repository.list_notifications(user_id, limit)

    def get_capability_template_catalog(self) -> dict[str, dict]:
        return self.capabilities.template_catalog()

    def get_capability_demand_backlog(self, limit: int = 50) -> list[dict]:
        return self.capabilities.demand_backlog(limit)

    def _handle_tool_capability_requirements(
        self,
        request: AgentRequest,
        evidence: list,
        progress_callback: Callable[[str, str], None] | None = None,
    ) -> None:
        for item in evidence:
            if not item.success or item.tool_name != "set_health_reminder":
                continue
            data = item.data
            capability = self.capabilities.schedule_or_build_reminder(
                user_id=request.user_id,
                reminder_id=str(data.get("id", "")),
                title=str(data.get("title", "健康提醒")),
                schedule=str(data.get("schedule", "")),
                base_time=request.timestamp,
                requirement=request.text,
            )
            data.update(capability)
            job_id = str(data.get("capability_job_id") or "")
            if not job_id:
                continue
            self._emit_progress(
                progress_callback,
                "提醒内容我已经听明白了。第一次使用需要先准备提醒能力，我正在后台完成，结果会马上告诉您。",
                "capability_building",
            )
            if request.source == "dashboard" or request.metadata.get("defer_capability_wait"):
                data["delivery"] = "capability_building"
                data["capability_job_status"] = "pending"
                continue
            job = self.capabilities.wait_for_job(job_id)
            if job and job.get("status") == "completed":
                data["delivery"] = "scheduled"
                data["capability_job_status"] = "completed"
                data["created_now"] = True
            elif job and job.get("status") == "failed":
                data["delivery"] = "failed"
                data["capability_job_status"] = "failed"
                data["delivery_error"] = str(job.get("error") or "能力创建未通过验证")
            else:
                data["capability_job_status"] = "pending"

    def _wait_for_capability_result(self, dynamic) -> str:
        job = self.capabilities.wait_for_job(dynamic.job_id)
        label = str(dynamic.data.get("label") or "新功能")
        if job:
            workflow_title = (
                job.get("config", {}).get("workflow", {}).get("title")
                if isinstance(job.get("config"), dict)
                else None
            )
            if workflow_title:
                label = str(workflow_title)
        delivery = (
            "创建结果已经通过语音通知您。"
            if self.capabilities.has_voice_output
            else "创建结果已经进入通知队列。"
        )
        if job and job.get("status") == "completed":
            return f"您需要的“{label}”功能已经创建好了，现在就可以使用。{delivery}"
        if job and job.get("status") == "failed":
            reason = str(job.get("error") or "没有通过安全验证")
            return f"您需要的“{label}”功能没有创建成功：{reason}。失败结果已经记录。{delivery}"
        return f"您需要的“{label}”功能没有留下可确认的最终结果；异常已经记录，请稍后重试。"

    @staticmethod
    def _emit_progress(
        callback: Callable[[str, str], None] | None,
        message: str,
        stage: str,
    ) -> None:
        if callback is None:
            return
        try:
            callback(message, stage)
        except Exception:
            # Progress delivery is observational and must not change the agent result.
            return

    def _request_missing_capability_if_needed(
        self,
        request: AgentRequest,
        result: AgentResult,
    ) -> str | None:
        if result.intent in {Intent.RISK_SCREENING, Intent.MEDICATION}:
            return None
        protected = ("诊断", "处方", "开药", "停药", "改剂量", "急救")
        if any(term in request.text for term in protected):
            return None
        limitation = (
            "目前不能", "现在不能", "还不能", "无法完成", "做不到", "没有这个功能",
            "没法直接", "无法直接", "不能直接",
        )
        requested_action = (
            "提醒", "打开", "关闭", "控制", "连接", "发送", "通知",
            "查询", "查一下", "搜索", "获取", "播报",
        )
        external_information = ("天气", "路况", "公交", "快递", "新闻", "汇率")
        if not any(term in result.answer for term in limitation):
            return None
        if not any(term in request.text for term in requested_action + external_information):
            return None
        if result.intent == Intent.REMINDER:
            return None
        return self.capabilities.request_unknown_capability(
            user_id=request.user_id,
            requirement=request.text,
        )

    @staticmethod
    def _defer_long_capability_wait(request: AgentRequest, template_name: str) -> bool:
        """Keep a physical voice turn responsive while a long skill build continues.

        Only declarative workflow synthesis is deferred. Deterministic health and
        reminder paths keep their existing completion semantics.
        """

        return bool(
            template_name == DECLARATIVE_WORKFLOW
            and request.metadata.get("defer_capability_wait")
        )

    def _finalize(self, request: AgentRequest, result: AgentResult, started: float) -> AgentResult:
        result.latency_ms = (time.perf_counter() - started) * 1000
        self.memory.commit(request, result)
        run_id = self.repository.record_run(request, result)
        self.evolution.observe(run_id, request, result, safety_violation=False)
        return result

    def close(self) -> None:
        self.capabilities.close()
        self.repository.close()


def create_default_agent(
    database_path: str | Path | None = None,
    model: TextModel | None = None,
    voice_output: VoiceOutput | None = None,
    skill_model: TextModel | None = None,
) -> CareAgent:
    settings = load_settings(database_path)
    repository = HealthRepository(settings.database_path)
    registry = create_health_tool_registry(
        weather_enabled=settings.weather_enabled,
        weather_timeout_seconds=settings.weather_timeout_seconds,
    )
    selected_model: TextModel = model or NullTextModel()
    if model is None and settings.model_api_base and settings.model_api_key and settings.model_name:
        selected_model = OpenAICompatibleModel(
            settings.model_api_base,
            settings.model_api_key,
            settings.model_name,
            thinking_mode="disabled",
        )
    selected_skill_model: TextModel = skill_model or selected_model
    if skill_model is None and settings.skill_model_api_base and settings.skill_model_api_key and settings.skill_model_name:
        selected_skill_model = OpenAICompatibleModel(
            settings.skill_model_api_base,
            settings.skill_model_api_key,
            settings.skill_model_name,
            timeout_seconds=120.0,
            json_mode=True,
            thinking_mode="enabled",
            stream_response=True,
        )
    return CareAgent(
        settings,
        repository,
        registry,
        selected_model,
        voice_output,
        skill_model=selected_skill_model,
    )
