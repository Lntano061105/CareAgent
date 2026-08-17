"""Live synthetic timing test for model-generated scheduled-task capability."""

from __future__ import annotations

import json
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from smartcare_agent import AgentRequest
from smartcare_agent.agent import CareAgent
from smartcare_agent.config import load_settings
from smartcare_agent.model_gateway import OpenAICompatibleModel, TextModel
from smartcare_agent.storage import HealthRepository
from smartcare_agent.tools import create_health_tool_registry


class RecordingVoiceOutput:
    def __init__(self):
        self.messages: list[str] = []
        self._lock = threading.Lock()

    def speak(self, text: str) -> None:
        with self._lock:
            self.messages.append(text)


class TimedModel:
    def __init__(self, role: str, delegate: TextModel):
        self.role = role
        self.delegate = delegate
        self.calls: list[dict[str, object]] = []

    def complete(self, system: str, user: str) -> str | None:
        started = time.perf_counter()
        result = self.delegate.complete(system, user)
        purpose = "other"
        if "自然语言提醒理解伙伴" in system:
            purpose = "reminder_understanding"
        elif "受限声明式技能合成器" in system:
            purpose = "workflow_synthesis"
        elif "陪伴技能体验共创伙伴" in system:
            purpose = "workflow_quality_review"
        elif "只负责把已经核验的工具结果" in system:
            purpose = "grounded_response_polish"
        self.calls.append({
            "role": self.role,
            "purpose": purpose,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "returned": result is not None,
        })
        return result


def main() -> int:
    output_dir = Path("test_artifacts/scheduled_task_skill").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    performance_advisories: list[str] = []
    voice = RecordingVoiceOutput()

    with tempfile.TemporaryDirectory() as directory:
        db_path = Path(directory) / "scheduled_task_skill.db"
        settings = load_settings(db_path)
        repository = HealthRepository(db_path)
        conversation_model = TimedModel(
            "conversation",
            OpenAICompatibleModel(
                settings.model_api_base,
                settings.model_api_key,
                settings.model_name,
                thinking_mode="disabled",
            ),
        )
        skill_model = TimedModel(
            "skill",
            OpenAICompatibleModel(
                settings.skill_model_api_base,
                settings.skill_model_api_key,
                settings.skill_model_name,
                timeout_seconds=120.0,
                json_mode=True,
                thinking_mode="enabled",
                stream_response=True,
            ),
        )
        agent = CareAgent(
            settings,
            repository,
            create_health_tool_registry(),
            conversation_model,
            voice_output=voice,
            skill_model=skill_model,
        )
        try:
            active_before = repository.list_active_capabilities()
            prompt = "晚上7点钟提醒我下楼散步"
            started = time.perf_counter()
            result = agent.run(AgentRequest(prompt, user_id="scheduled_task_user", source="voice"))
            total_elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            evidence = result.evidence[0].data if result.evidence else {}
            job_id = str(evidence.get("capability_job_id") or "")
            job = repository.get_capability_job(job_id) if job_id else None
            events = repository.list_scheduled_events("scheduled_task_user")
            reminders = repository.list_reminders("scheduled_task_user")
            active_after = repository.list_active_capabilities()
            build_events = repository.list_capability_build_events(job_id) if job_id else []
            capability_elapsed_ms = (
                round((float(job["completed_at"]) - float(job["created_at"])) * 1000, 2)
                if job and job.get("completed_at")
                else None
            )
            scheduled = events[0] if events else None
            scheduled_time = (
                datetime.fromtimestamp(float(scheduled["run_at"])).astimezone().isoformat(timespec="seconds")
                if scheduled
                else None
            )

            if active_before:
                failures.append("temporary database was not empty before the test")
            if not job or job.get("status") != "completed":
                failures.append("scheduled-task capability did not reach completed state")
            if evidence.get("delivery") != "scheduled":
                failures.append("reminder was not scheduled after capability creation")
            if not scheduled:
                failures.append("scheduled event was not persisted")
            if scheduled:
                target = datetime.fromtimestamp(float(scheduled["run_at"]))
                if (target.hour, target.minute) != (19, 0):
                    failures.append("scheduled event was not normalized to 19:00")
                if scheduled.get("repeat_seconds") is not None:
                    failures.append("one-time request was incorrectly expanded into a repeating reminder")
            reminder_title = str(reminders[0]["title"]) if reminders else ""
            if reminder_title != "下楼散步":
                failures.append(f"reminder title retained extra text: {reminder_title}")
            if evidence.get("interpretation_source") != "dialogue_model_reminder_understanding":
                failures.append("reminder did not use dialogue-model reminder understanding")
            if not any(item["stage"] == "validate_reminder_time" for item in build_events):
                failures.append("deterministic reminder-time validation was not recorded")
            required_build_stages = {
                "synthesize_workflow",
                "plan_workflow_validation",
                "sandbox_test",
                "dialogue_simulation",
                "permission_security_scan",
                "model_quality_review",
                "hot_load",
                "schedule_created",
            }
            missing_build_stages = sorted(
                required_build_stages - {str(item["stage"]) for item in build_events}
            )
            if missing_build_stages:
                failures.append(
                    "model-generated reminder pipeline missed stages: "
                    + ", ".join(missing_build_stages)
                )
            capability_plan = dict(job.get("config", {}).get("capability_plan", {})) if job else {}
            if capability_plan.get("required_tools") != ["set_health_reminder"]:
                failures.append("capability plan did not preserve the registered reminder tool")
            if capability_plan.get("required_permissions") != ["health:write"]:
                failures.append("capability plan did not preserve least-privilege reminder access")
            if set(capability_plan.get("required_inputs") or []) != {"note", "schedule", "title"}:
                failures.append("capability plan did not preserve the reminder tool input contract")
            skill_model_configured = bool(
                settings.skill_model_api_base
                and settings.skill_model_api_key
                and settings.skill_model_name
            )
            skill_model_response_received = any(bool(call.get("returned")) for call in skill_model.calls)
            if not skill_model_configured:
                failures.append("independent skill-model configuration is incomplete")
            if not any(call.get("purpose") == "workflow_synthesis" for call in skill_model.calls):
                failures.append("independent skill model did not synthesize the reminder workflow")
            first_pass_fast_path = len(skill_model.calls) == 1
            if not first_pass_fast_path:
                performance_advisories.append(
                    "registered-tool candidate required bounded repair attempts; "
                    f"observed {len(skill_model.calls)}"
                )
            if not skill_model_response_received:
                failures.append("independent skill model did not return a response")
            quality_review_events = [
                item for item in build_events if item["stage"] == "model_quality_review"
            ]
            quality_review_event = next(
                (
                    item
                    for item in reversed(quality_review_events)
                    if item.get("status") == "deferred"
                    and item.get("detail", {}).get("reason")
                    == "registered_tool_contract_fast_path"
                ),
                None,
            )
            if not quality_review_event:
                failures.append("registered-tool quality review was not recorded as deferred")

            report = {
                "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "synthetic_data": True,
                "prompt": prompt,
                "answer": result.answer,
                "intent": result.intent.value,
                "total_elapsed_ms": total_elapsed_ms,
                "capability_job_elapsed_ms": capability_elapsed_ms,
                "conversation_model": {
                    "name": settings.model_name,
                    "thinking_mode": "disabled",
                    "calls": conversation_model.calls,
                },
                "skill_model": {
                    "name": settings.skill_model_name,
                    "thinking_mode": "enabled",
                    "json_mode": True,
                    "transport": "streaming_sse",
                    "completion_detection": "finish_reason_or_done_marker",
                    "inactivity_timeout_seconds": 120.0,
                    "demo_relaxed_skill_review": settings.demo_relaxed_skill_review,
                    "calls": skill_model.calls,
                    "configured": skill_model_configured,
                    "call_boundary_entered": bool(skill_model.calls),
                    "real_request_eligible": skill_model_configured and bool(skill_model.calls),
                    "response_received": skill_model_response_received,
                    "first_pass_fast_path": first_pass_fast_path,
                    "reason": (
                        "first reminder uses bounded independent skill-model generation attempts; "
                        "the first candidate that passes deterministic validation can hot load, "
                        "while experience review is deferred to feedback or a later version"
                    ),
                },
                "job": job,
                "build_events": build_events,
                "evidence": evidence,
                "scheduled_time": scheduled_time,
                "scheduled_events": events,
                "reminders": reminders,
                "active_capabilities_before": active_before,
                "active_capabilities_after": active_after,
                "voice_events": list(voice.messages),
                "failures": failures,
                "performance_advisories": performance_advisories,
            }
        finally:
            agent.close()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"scheduled_task_skill_{stamp}.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "failure_count": len(failures),
        "failures": failures,
        "total_elapsed_ms": report["total_elapsed_ms"],
        "capability_job_elapsed_ms": report["capability_job_elapsed_ms"],
        "scheduled_time": report["scheduled_time"],
        "conversation_model_calls": len(report["conversation_model"]["calls"]),
        "skill_model_calls": len(report["skill_model"]["calls"]),
        "first_pass_fast_path": report["skill_model"]["first_pass_fast_path"],
        "performance_advisories": report["performance_advisories"],
        "json_path": str(json_path),
    }, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
