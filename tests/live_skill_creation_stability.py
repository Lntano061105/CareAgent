"""Run sequential live skill-creation trials and aggregate stability evidence."""

from __future__ import annotations

import json
import math
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any


DEFAULT_TRIAL_COUNT = 10
REQUIRED_PLAN_SAFETY_RULES = {
    "flat_response_placeholders_only",
    "least_privilege",
    "no_unverified_completion_claim",
    "registered_tools_only",
    "sandbox_before_activation",
}


def _percentile_90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(0.9 * len(ordered)) - 1)
    return round(ordered[index], 2)


def _summarize_trial(index: int, process: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "trial": index,
        "process_exit_code": process.returncode,
        "success": False,
        "failure_count": 1,
        "failures": [],
    }
    try:
        child_summary = json.loads(process.stdout)
        summary.update({
            "test_harness_findings": list(child_summary.get("failures") or []),
            "total_elapsed_ms": child_summary.get("total_elapsed_ms"),
            "capability_job_elapsed_ms": child_summary.get("capability_job_elapsed_ms"),
            "scheduled_time": child_summary.get("scheduled_time"),
            "conversation_model_calls": child_summary.get("conversation_model_calls"),
            "skill_model_calls": child_summary.get("skill_model_calls"),
            "artifact": child_summary.get("json_path"),
        })
        artifact_path = Path(str(child_summary["json_path"]))
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        job_config = dict(artifact.get("job", {}).get("config", {}))
        capability_plan = dict(job_config.get("capability_plan", {}))
        plan_validation_event = next(
            (
                item
                for item in reversed(artifact.get("build_events", []))
                if item.get("stage") == "plan_workflow_validation"
                and item.get("status") == "completed"
            ),
            None,
        )
        test_journey_outcomes = {
            item.get("expected")
            for item in capability_plan.get("test_journeys", [])
            if isinstance(item, dict)
        }
        quality_events = [
            item
            for item in artifact.get("build_events", [])
            if item.get("stage") == "model_quality_review"
        ]
        quality_event = next(
            (
                item
                for item in reversed(quality_events)
                if item.get("status") == "deferred"
                and item.get("detail", {}).get("reason")
                == "registered_tool_contract_fast_path"
            ),
            None,
        )
        candidate_attempts = [
            int(item.get("detail", {}).get("attempt") or 0)
            for item in artifact.get("build_events", [])
            if item.get("stage") == "synthesize_workflow"
            and item.get("status") == "completed"
        ]
        candidate_attempt_count = max(candidate_attempts, default=0)
        summary.update({
            "conversation_model_name": artifact.get("conversation_model", {}).get("name"),
            "conversation_thinking_mode": artifact.get("conversation_model", {}).get(
                "thinking_mode"
            ),
            "skill_model_name": artifact.get("skill_model", {}).get("name"),
            "skill_thinking_mode": artifact.get("skill_model", {}).get("thinking_mode"),
            "skill_model_configured": artifact.get("skill_model", {}).get("configured"),
            "skill_model_response_received": artifact.get("skill_model", {}).get(
                "response_received"
            ),
            "skill_call_elapsed_ms": [
                call.get("elapsed_ms")
                for call in artifact.get("skill_model", {}).get("calls", [])
            ],
            "build_stages": [
                {"stage": item.get("stage"), "status": item.get("status")}
                for item in artifact.get("build_events", [])
            ],
            "quality_review_status": quality_event.get("status") if quality_event else None,
            "quality_review_reason": (
                quality_event.get("detail", {}).get("reason") if quality_event else None
            ),
            "job_status": artifact.get("job", {}).get("status"),
            "evidence_delivery": artifact.get("evidence", {}).get("delivery"),
            "scheduled_event_count": len(artifact.get("scheduled_events", [])),
            "reminder_title": (
                artifact.get("reminders", [{}])[0].get("title")
                if artifact.get("reminders")
                else None
            ),
            "plan_validation_passed": plan_validation_event is not None,
            "plan_required_tools": capability_plan.get("required_tools"),
            "plan_required_permissions": capability_plan.get("required_permissions"),
            "plan_required_inputs": capability_plan.get("required_inputs"),
            "plan_safety_rules": capability_plan.get("safety_rules"),
            "plan_test_journey_outcomes": sorted(
                str(value) for value in test_journey_outcomes if value
            ),
            "candidate_attempt_count": candidate_attempt_count,
        })
        summary["first_pass_fast_path"] = candidate_attempt_count == 1
        summary["repair_attempt_count"] = max(0, candidate_attempt_count - 1)
        summary["model_retry_without_candidate_count"] = max(
            0,
            int(summary["skill_model_calls"] or 0) - candidate_attempt_count,
        )
        functional_failures: list[str] = []
        if summary["job_status"] != "completed":
            functional_failures.append("capability job did not complete")
        if summary["evidence_delivery"] != "scheduled" or summary["scheduled_event_count"] != 1:
            functional_failures.append("reminder was not scheduled exactly once")
        if summary["reminder_title"] != "下楼散步":
            functional_failures.append("reminder title was not grounded")
        if not summary["skill_model_configured"] or not summary["skill_model_response_received"]:
            functional_failures.append("independent skill model did not return a response")
        if not quality_event:
            functional_failures.append("no validated registered-tool fast-path candidate activated")
        if not summary["plan_validation_passed"]:
            functional_failures.append("capability plan validation did not complete")
        if summary["plan_required_tools"] != ["set_health_reminder"]:
            functional_failures.append("capability plan tools did not match the registry result")
        if summary["plan_required_permissions"] != ["health:write"]:
            functional_failures.append("capability plan did not use the expected minimum permission")
        if set(summary["plan_required_inputs"] or []) != {"title", "schedule", "note"}:
            functional_failures.append("capability plan inputs did not match the tool contract")
        if set(summary["plan_safety_rules"] or []) != REQUIRED_PLAN_SAFETY_RULES:
            functional_failures.append("capability plan safety rules were incomplete or unexpected")
        if not {"follow_up", "tool_call"}.issubset(
            set(summary["plan_test_journey_outcomes"])
        ):
            functional_failures.append("capability plan test journeys did not cover complete and missing input")
        if summary["conversation_thinking_mode"] != "disabled":
            functional_failures.append("conversation model thinking mode was not disabled")
        if summary["skill_thinking_mode"] != "enabled":
            functional_failures.append("skill model thinking mode was not enabled")
        summary["failures"] = functional_failures
        summary["failure_count"] = len(functional_failures)
        summary["success"] = not functional_failures
    except Exception as exc:
        summary["failures"] = [f"trial result could not be aggregated: {type(exc).__name__}: {exc}"]
        summary["stderr_tail"] = process.stderr[-1000:]
    return summary


def _write_markdown(path: Path, report: dict[str, Any]) -> None:
    latency = report["latency_ms"]
    trial_count = int(report["trial_count"])
    lines = [
        f"# 独立技能创建 {trial_count} 次真实稳定性测试",
        "",
        f"- 开始时间：{report['started_at']}",
        f"- 完成时间：{report['completed_at']}",
        "- 测试请求：虚构的‘晚上7点钟提醒我下楼散步’",
        "- 每轮初始状态：独立临时数据库，0 个动态技能",
        f"- 成功率：{report['success_count']}/{report['trial_count']} "
        f"({report['success_rate_percent']:.2f}%)",
        f"- 首次候选直接通过率：{report['first_pass_count']}/{report['trial_count']} "
        f"({report['first_pass_rate_percent']:.2f}%)",
        f"- 规划一致性验证通过：{report['plan_validation_count']}/{report['trial_count']}",
        f"- 规划契约完整：{report['plan_contract_count']}/{report['trial_count']}",
        f"- 技能模型请求总数：{report['skill_model_request_count']}",
        f"- 生成候选总数：{report['candidate_attempt_count']}",
        f"- 候选修订总数：{report['candidate_repair_count']}",
        f"- 未形成候选的模型重试：{report['model_retry_without_candidate_count']}",
        f"- 总耗时均值：{float(latency['mean'] or 0) / 1000:.3f} 秒",
        f"- 总耗时中位数：{float(latency['median'] or 0) / 1000:.3f} 秒",
        f"- 总耗时 P90：{float(latency['p90'] or 0) / 1000:.3f} 秒",
        f"- 总耗时范围：{float(latency['min'] or 0) / 1000:.3f}–"
        f"{float(latency['max'] or 0) / 1000:.3f} 秒",
        "",
        "| 轮次 | 最终创建 | 首次候选通过 | 候选版本 | 总耗时(s) | 能力构建(s) | 技能模型请求 | 未形成候选的重试 | 技能模型总耗时(s) | 调度时间 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for trial in report["trials"]:
        skill_times = trial.get("skill_call_elapsed_ms") or []
        skill_seconds = sum(float(value or 0) for value in skill_times) / 1000
        lines.append(
            f"| {trial['trial']} | {'通过' if trial['success'] else '失败'} | "
            f"{'是' if trial.get('first_pass_fast_path') else '否'} | "
            f"{trial.get('candidate_attempt_count', 0)} | "
            f"{float(trial.get('total_elapsed_ms') or 0) / 1000:.3f} | "
            f"{float(trial.get('capability_job_elapsed_ms') or 0) / 1000:.3f} | "
            f"{trial.get('skill_model_calls', 0)} | "
            f"{trial.get('model_retry_without_candidate_count', 0)} | "
            f"{skill_seconds:.3f} | "
            f"{trial.get('scheduled_time') or '-'} |"
        )
    lines.extend([
        "",
        "最终创建成功率、首次候选直接通过率和技能模型底层请求次数分开统计。未形成候选的断连、空返回或网关重试不计为候选修订；候选进入平台验证并失败后重新生成，才计为新的候选版本。最终激活候选仍必须通过规划一致性、结构校验、沙箱、虚构用户多轮模拟、权限扫描、热加载和调度。模型体验复核必须明确记录为延后，而不是伪装成已经通过。",
        "",
        "本测试仅使用虚构数据，是科研原型的工程稳定性样本，不构成生产可靠性、临床有效性或物理扬声器播放证明。",
    ])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _build_report(
    trials: list[dict[str, Any]],
    started_at: str,
    *,
    reanalyzed_from: str | None = None,
) -> dict[str, Any]:
    latencies = [
        float(trial["total_elapsed_ms"])
        for trial in trials
        if trial.get("total_elapsed_ms") is not None
    ]
    success_count = sum(1 for trial in trials if trial["success"])
    first_pass_count = sum(1 for trial in trials if trial.get("first_pass_fast_path"))
    plan_validation_count = sum(
        1 for trial in trials if trial.get("plan_validation_passed")
    )
    plan_contract_count = sum(
        1
        for trial in trials
        if trial.get("plan_required_tools") == ["set_health_reminder"]
        and trial.get("plan_required_permissions") == ["health:write"]
        and set(trial.get("plan_required_inputs") or []) == {"title", "schedule", "note"}
        and set(trial.get("plan_safety_rules") or []) == REQUIRED_PLAN_SAFETY_RULES
        and {"follow_up", "tool_call"}.issubset(
            set(trial.get("plan_test_journey_outcomes") or [])
        )
    )
    skill_model_request_count = sum(
        int(trial.get("skill_model_calls") or 0) for trial in trials
    )
    candidate_attempt_count = sum(
        int(trial.get("candidate_attempt_count") or 0) for trial in trials
    )
    candidate_repair_count = sum(
        int(trial.get("repair_attempt_count") or 0) for trial in trials
    )
    model_retry_without_candidate_count = sum(
        int(trial.get("model_retry_without_candidate_count") or 0) for trial in trials
    )
    report: dict[str, Any] = {
        "started_at": started_at,
        "completed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "synthetic_data": True,
        "trial_count": len(trials),
        "success_count": success_count,
        "failure_count": len(trials) - success_count,
        "success_rate_percent": round(success_count / len(trials) * 100, 2),
        "first_pass_count": first_pass_count,
        "first_pass_rate_percent": round(first_pass_count / len(trials) * 100, 2),
        "plan_validation_count": plan_validation_count,
        "plan_contract_count": plan_contract_count,
        "skill_model_request_count": skill_model_request_count,
        "candidate_attempt_count": candidate_attempt_count,
        "candidate_repair_count": candidate_repair_count,
        "model_retry_without_candidate_count": model_retry_without_candidate_count,
        "latency_ms": {
            "mean": round(statistics.mean(latencies), 2) if latencies else None,
            "median": round(statistics.median(latencies), 2) if latencies else None,
            "p90": _percentile_90(latencies),
            "min": round(min(latencies), 2) if latencies else None,
            "max": round(max(latencies), 2) if latencies else None,
        },
        "trials": trials,
    }
    if reanalyzed_from:
        report["reanalyzed_from"] = reanalyzed_from
        report["audit_note"] = (
            "The audited report reruns the current deterministic aggregation against the "
            "original per-trial artifacts. It preserves the raw report while correcting "
            "earlier aggregation defects and separating eventual creation from first-pass "
            "performance."
        )
    return report


def _save_report(output_dir: Path, report: dict[str, Any], *, audited: bool = False) -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    marker = "_audited" if audited else ""
    trial_count = int(report["trial_count"])
    json_path = output_dir / (
        f"skill_creation_stability_{trial_count}_runs{marker}_{stamp}.json"
    )
    markdown_path = output_dir / (
        f"SKILL_CREATION_STABILITY_{trial_count}_RUNS{marker.upper()}_{stamp}.md"
    )
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(markdown_path, report)
    print(json.dumps({
        "completed": True,
        "success_count": report["success_count"],
        "failure_count": report["failure_count"],
        "success_rate_percent": report["success_rate_percent"],
        "first_pass_count": report["first_pass_count"],
        "first_pass_rate_percent": report["first_pass_rate_percent"],
        "plan_validation_count": report["plan_validation_count"],
        "plan_contract_count": report["plan_contract_count"],
        "skill_model_request_count": report["skill_model_request_count"],
        "candidate_attempt_count": report["candidate_attempt_count"],
        "candidate_repair_count": report["candidate_repair_count"],
        "model_retry_without_candidate_count": report[
            "model_retry_without_candidate_count"
        ],
        "latency_ms": report["latency_ms"],
        "json_path": str(json_path),
        "markdown_path": str(markdown_path),
    }, ensure_ascii=False), flush=True)
    return 0 if report["success_count"] == report["trial_count"] else 1


def _reanalyze(project_root: Path, source_path: Path) -> int:
    source = json.loads(source_path.read_text(encoding="utf-8"))
    trials: list[dict[str, Any]] = []
    for prior in source.get("trials", []):
        child_summary = {
            "failure_count": prior.get("failure_count", 0),
            "failures": prior.get("failures", []),
            "total_elapsed_ms": prior.get("total_elapsed_ms"),
            "capability_job_elapsed_ms": prior.get("capability_job_elapsed_ms"),
            "scheduled_time": prior.get("scheduled_time"),
            "conversation_model_calls": prior.get("conversation_model_calls"),
            "skill_model_calls": prior.get("skill_model_calls"),
            "json_path": prior.get("artifact"),
        }
        process = subprocess.CompletedProcess(
            args=[],
            returncode=int(prior.get("process_exit_code", 0)),
            stdout=json.dumps(child_summary, ensure_ascii=False),
            stderr="",
        )
        trial = _summarize_trial(int(prior["trial"]), process)
        trial["wall_elapsed_ms"] = prior.get("wall_elapsed_ms")
        trials.append(trial)
    report = _build_report(
        trials,
        str(source.get("started_at") or ""),
        reanalyzed_from=str(source_path),
    )
    output_dir = project_root / "test_artifacts" / "scheduled_task_skill"
    return _save_report(output_dir, report, audited=True)


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    output_dir = project_root / "test_artifacts" / "scheduled_task_skill"
    output_dir.mkdir(parents=True, exist_ok=True)
    if len(sys.argv) == 3 and sys.argv[1] == "--reanalyze":
        return _reanalyze(project_root, Path(sys.argv[2]).resolve())
    trial_count = DEFAULT_TRIAL_COUNT
    if len(sys.argv) == 3 and sys.argv[1] == "--trials":
        trial_count = int(sys.argv[2])
        if not 1 <= trial_count <= 100:
            raise SystemExit("--trials must be between 1 and 100")
    elif len(sys.argv) != 1:
        raise SystemExit("usage: live_skill_creation_stability.py [--trials COUNT]")
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    trials: list[dict[str, Any]] = []
    environment = os.environ.copy()
    environment["PYTHONPATH"] = "src"

    for index in range(1, trial_count + 1):
        wall_started = time.perf_counter()
        process = subprocess.run(
            [sys.executable, "tests/live_scheduled_task_skill.py"],
            cwd=project_root,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        trial = _summarize_trial(index, process)
        trial["wall_elapsed_ms"] = round((time.perf_counter() - wall_started) * 1000, 2)
        trials.append(trial)
        print(json.dumps({
            "trial": index,
            "success": trial["success"],
            "total_elapsed_ms": trial.get("total_elapsed_ms"),
            "skill_model_calls": trial.get("skill_model_calls"),
            "failures": trial.get("failures", []),
        }, ensure_ascii=False), flush=True)

    report = _build_report(trials, started_at)
    return _save_report(output_dir, report)


if __name__ == "__main__":
    raise SystemExit(main())
