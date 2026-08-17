"""Run sequential live five-minute reminder trials from an empty capability store."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from live_scheduled_task_skill import RecordingVoiceOutput, TimedModel
from smartcare_agent import AgentRequest
from smartcare_agent.agent import CareAgent
from smartcare_agent.config import load_settings
from smartcare_agent.model_gateway import OpenAICompatibleModel
from smartcare_agent.storage import HealthRepository
from smartcare_agent.tools import create_health_tool_registry


PROMPT = "5分钟后提醒我下楼散步"
USER_ID = "relative_reminder_timing_user"
EXPECTED_DELAY_SECONDS = 300.0
REQUIRED_PLAN_STAGES = {
    "synthesize_workflow",
    "plan_workflow_validation",
    "sandbox_test",
    "dialogue_simulation",
    "permission_security_scan",
    "hot_load",
    "schedule_created",
}


def iso_time(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value).astimezone().isoformat(timespec="milliseconds")


def run_trial(index: int) -> dict[str, Any]:
    failures: list[str] = []
    voice = RecordingVoiceOutput()
    with tempfile.TemporaryDirectory() as directory:
        db_path = Path(directory) / "relative_reminder.db"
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
            request_time = time.time()
            expected_run_at = request_time + EXPECTED_DELAY_SECONDS
            result = agent.run(
                AgentRequest(
                    PROMPT,
                    user_id=USER_ID,
                    source="voice",
                    timestamp=request_time,
                )
            )
            agent_returned_at = time.time()
            evidence = result.evidence[0].data if result.evidence else {}
            job_id = str(evidence.get("capability_job_id") or "")
            job = repository.get_capability_job(job_id) if job_id else None
            build_events = repository.list_capability_build_events(job_id) if job_id else []
            scheduled_events = repository.list_scheduled_events(USER_ID)
            event = scheduled_events[0] if scheduled_events else None
            run_at = float(event["run_at"]) if event else None
            skill_completed_at = (
                float(job["completed_at"])
                if job and job.get("completed_at") is not None
                else None
            )

            if active_before:
                failures.append("temporary database was not empty")
            if not job or job.get("status") != "completed":
                failures.append("capability job did not complete")
            if evidence.get("delivery") != "scheduled":
                failures.append("initial request did not create a scheduled event")
            if not event:
                failures.append("scheduled event was not persisted")
            if run_at is not None and abs(run_at - expected_run_at) > 1.0:
                failures.append("run_at was not anchored to request_time + 300 seconds")
            if event and event.get("repeat_seconds") is not None:
                failures.append("five-minute request became a repeating reminder")
            reminders = repository.list_reminders(USER_ID)
            title = str(reminders[0]["title"]) if reminders else ""
            if title != "下楼散步":
                failures.append(f"reminder title was not grounded: {title}")
            observed_stages = {str(item["stage"]) for item in build_events}
            missing_stages = sorted(REQUIRED_PLAN_STAGES - observed_stages)
            if missing_stages:
                failures.append("missing build stages: " + ", ".join(missing_stages))

            wait_deadline = max(expected_run_at, time.time()) + 20.0
            fired_event: dict[str, Any] | None = None
            reminder_notification: dict[str, Any] | None = None
            while time.time() < wait_deadline:
                current_events = repository.list_scheduled_events(USER_ID)
                fired_event = current_events[0] if current_events else None
                notifications = repository.list_notifications(USER_ID)
                reminder_notification = next(
                    (
                        item
                        for item in notifications
                        if item.get("event_type") == "scheduled_reminder"
                    ),
                    None,
                )
                if (
                    fired_event
                    and fired_event.get("status") == "fired"
                    and reminder_notification is not None
                ):
                    break
                time.sleep(0.1)

            fired_at = (
                float(fired_event["fired_at"])
                if fired_event and fired_event.get("fired_at") is not None
                else None
            )
            notification_at = (
                float(reminder_notification["created_at"])
                if reminder_notification is not None
                else None
            )
            build_finished_before_due = bool(
                skill_completed_at is not None and skill_completed_at <= expected_run_at
            )
            if not fired_event or fired_event.get("status") != "fired":
                failures.append("scheduled event did not fire")
            if reminder_notification is None:
                failures.append("scheduled reminder notification was not published")
            if fired_at is not None and fired_at < expected_run_at - 0.5:
                failures.append("reminder fired before request_time + 300 seconds")
            if build_finished_before_due and fired_at is not None and fired_at - expected_run_at > 3.0:
                failures.append("reminder fired more than three seconds late")
            if (
                not build_finished_before_due
                and fired_at is not None
                and skill_completed_at is not None
                and fired_at - skill_completed_at > 3.0
            ):
                failures.append("overdue reminder was not published promptly after skill completion")

            candidate_attempts = [
                int(item.get("detail", {}).get("attempt") or 0)
                for item in build_events
                if item.get("stage") == "synthesize_workflow"
                and item.get("status") == "completed"
            ]
            candidate_count = max(candidate_attempts, default=0)
            trial = {
                "trial": index,
                "success": not failures,
                "failures": failures,
                "synthetic_data": True,
                "prompt": PROMPT,
                "request_time": request_time,
                "request_time_iso": iso_time(request_time),
                "expected_run_at": expected_run_at,
                "expected_run_at_iso": iso_time(expected_run_at),
                "scheduled_run_at": run_at,
                "scheduled_run_at_iso": iso_time(run_at),
                "skill_completed_at": skill_completed_at,
                "skill_completed_at_iso": iso_time(skill_completed_at),
                "agent_returned_at": agent_returned_at,
                "fired_at": fired_at,
                "fired_at_iso": iso_time(fired_at),
                "notification_at": notification_at,
                "notification_at_iso": iso_time(notification_at),
                "scheduled_offset_seconds": (
                    round(run_at - request_time, 3) if run_at is not None else None
                ),
                "skill_build_seconds": (
                    round(skill_completed_at - request_time, 3)
                    if skill_completed_at is not None
                    else None
                ),
                "fire_offset_seconds": (
                    round(fired_at - request_time, 3) if fired_at is not None else None
                ),
                "fire_lateness_seconds": (
                    round(fired_at - expected_run_at, 3) if fired_at is not None else None
                ),
                "build_finished_before_due": build_finished_before_due,
                "conversation_model": settings.model_name,
                "conversation_thinking_mode": "disabled",
                "conversation_model_requests": len(conversation_model.calls),
                "skill_model": settings.skill_model_name,
                "skill_thinking_mode": "enabled",
                "skill_model_requests": len(skill_model.calls),
                "skill_model_response_received": any(
                    bool(call.get("returned")) for call in skill_model.calls
                ),
                "candidate_count": candidate_count,
                "candidate_repairs": max(0, candidate_count - 1),
                "plan_validation_completed": any(
                    item.get("stage") == "plan_workflow_validation"
                    and item.get("status") == "completed"
                    for item in build_events
                ),
                "notification_text": (
                    str(reminder_notification.get("content") or "")
                    if reminder_notification
                    else ""
                ),
                "recording_voice_event_count": len(voice.messages),
            }
            return trial
        finally:
            agent.close()


def write_markdown(path: Path, report: dict[str, Any]) -> None:
    lines = [
        "# 五分钟相对提醒 3 轮真实到期测试",
        "",
        f"- 请求：虚构的“{PROMPT}”",
        "- 每轮：独立临时数据库，从 0 个动态技能开始",
        f"- 最终成功：{report['success_count']}/{report['trial_count']}",
        f"- 按请求时间锚定：{report['request_anchored_count']}/{report['trial_count']}",
        f"- 技能在到期前完成：{report['build_before_due_count']}/{report['trial_count']}",
        "",
        "| 轮次 | 请求时间 | 技能完成 | 计划到期 | 实际触发 | 技能耗时(s) | 触发偏差(s) | 候选数 | 结果 |",
        "|---:|---|---|---|---|---:|---:|---:|---|",
    ]
    for trial in report["trials"]:
        lines.append(
            f"| {trial['trial']} | {trial['request_time_iso']} | "
            f"{trial['skill_completed_at_iso']} | {trial['expected_run_at_iso']} | "
            f"{trial['fired_at_iso']} | {float(trial.get('skill_build_seconds') or 0):.3f} | "
            f"{float(trial.get('fire_lateness_seconds') or 0):.3f} | "
            f"{trial.get('candidate_count', 0)} | {'通过' if trial['success'] else '失败'} |"
        )
    lines.extend(
        [
            "",
            "计划时间必须等于用户请求时间加 300 秒，而不是技能完成时间加 300 秒。若技能在到期前完成，实际通知允许最多晚 3 秒；若技能构建超过五分钟，则测试要求过期事件在技能完成后 3 秒内补发，并单独标记为逾期。",
            "",
            "RecordingVoiceOutput 只证明通知进入语音输出适配器，不证明物理扬声器真实发声。本测试使用虚构事项，不构成生产可靠性或临床有效性证据。",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.trials <= 10:
        raise SystemExit("--trials must be between 1 and 10")

    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    trials: list[dict[str, Any]] = []
    for index in range(1, args.trials + 1):
        trial = run_trial(index)
        trials.append(trial)
        print(
            json.dumps(
                {
                    "trial": index,
                    "success": trial["success"],
                    "skill_build_seconds": trial["skill_build_seconds"],
                    "scheduled_offset_seconds": trial["scheduled_offset_seconds"],
                    "fire_offset_seconds": trial["fire_offset_seconds"],
                    "fire_lateness_seconds": trial["fire_lateness_seconds"],
                    "candidate_count": trial["candidate_count"],
                    "failures": trial["failures"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    report = {
        "started_at": started_at,
        "completed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "synthetic_data": True,
        "trial_count": len(trials),
        "success_count": sum(1 for item in trials if item["success"]),
        "request_anchored_count": sum(
            1
            for item in trials
            if item.get("scheduled_offset_seconds") is not None
            and abs(float(item["scheduled_offset_seconds"]) - EXPECTED_DELAY_SECONDS) <= 1.0
        ),
        "build_before_due_count": sum(
            1 for item in trials if item.get("build_finished_before_due")
        ),
        "trials": trials,
    }
    output_dir = Path("test_artifacts/scheduled_task_skill").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"relative_reminder_5min_3_runs_{stamp}.json"
    markdown_path = output_dir / f"RELATIVE_REMINDER_5MIN_3_RUNS_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(markdown_path, report)
    print(
        json.dumps(
            {
                "completed": True,
                "success_count": report["success_count"],
                "trial_count": report["trial_count"],
                "request_anchored_count": report["request_anchored_count"],
                "build_before_due_count": report["build_before_due_count"],
                "json_path": str(json_path),
                "markdown_path": str(markdown_path),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0 if report["success_count"] == report["trial_count"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
