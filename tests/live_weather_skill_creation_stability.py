"""Run sequential, isolated live weather-skill creation trials and aggregate evidence."""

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


def _p90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(len(ordered) * 0.9) - 1)], 2)


def _weather_evidence(turn: dict[str, Any]) -> dict[str, Any] | None:
    for evidence in turn.get("evidence", []):
        if evidence.get("tool_name") == "get_current_weather":
            return evidence
    return None


def _summarize_trial(index: int, process: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    trial: dict[str, Any] = {
        "trial": index,
        "process_exit_code": process.returncode,
        "success": False,
        "failures": [],
    }
    try:
        child = json.loads(process.stdout)
        artifact_path = Path(str(child["json_path"]))
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        turns = list(artifact.get("turns") or [])
        first = dict(turns[0]) if len(turns) >= 1 else {}
        second = dict(turns[1]) if len(turns) >= 2 else {}
        weather_evidence = _weather_evidence(second)
        job = dict(artifact.get("capability_job") or {})
        build_events = list(job.get("build_events") or artifact.get("build_events") or [])
        candidate_attempts = [
            int(item.get("detail", {}).get("attempt") or 0)
            for item in build_events
            if item.get("stage") == "synthesize_workflow"
            and item.get("status") == "completed"
        ]
        candidate_attempt_count = max(candidate_attempts, default=0)
        failures = list(artifact.get("failures") or child.get("failures") or [])
        if process.returncode != 0 and not failures:
            failures.append(f"weather smoke process exited with {process.returncode}")
        if job.get("status") != "completed":
            failures.append("weather capability job did not complete")
        asks_for_location = any(
            term in str(first.get("answer") or "")
            for term in ("城市", "地区", "哪里", "哪儿")
        )
        if not asks_for_location and not any("location" in item.lower() for item in failures):
            failures.append("first turn did not ask for a location")
        if (
            (weather_evidence is None or not weather_evidence.get("success"))
            and not any("weather tool" in item.lower() or "weather evidence" in item.lower() for item in failures)
        ):
            failures.append("city follow-up did not obtain successful weather evidence")
        if "伞" not in str(second.get("answer") or "") and not any(
            "umbrella question" in item.lower() for item in failures
        ):
            failures.append("final answer did not answer the original umbrella question")
        if artifact.get("pending_context_after_second") is not None and not any(
            "pending context" in item.lower() for item in failures
        ):
            failures.append("pending context was not cleared after execution")
        conversation = dict(artifact.get("conversation_model") or {})
        skill = dict(artifact.get("skill_model") or {})
        if not conversation.get("configured"):
            failures.append("conversation-model configuration is incomplete")
        if conversation.get("thinking_mode") != "disabled":
            failures.append("conversation-model thinking mode was not disabled")
        if not skill.get("configured"):
            failures.append("independent skill-model configuration is incomplete")
        if skill.get("selection") != "independent_skill_model":
            failures.append("skill model fell back instead of using the independent model")
        if skill.get("thinking_mode") != "enabled":
            failures.append("independent skill-model thinking mode was not enabled")
        if (
            not any(call.get("purpose") == "workflow_synthesis" and call.get("returned") for call in skill.get("calls", []))
            and not any("workflow candidate" in item.lower() for item in failures)
        ):
            failures.append("independent skill model did not return a workflow candidate")
        trial.update({
            "artifact": str(artifact_path),
            "markdown_artifact": str(child.get("markdown_path") or ""),
            "first_turn_latency_ms": first.get("latency_ms"),
            "second_turn_latency_ms": second.get("latency_ms"),
            "end_to_end_latency_ms": round(
                float(first.get("latency_ms") or 0) + float(second.get("latency_ms") or 0), 2
            ),
            "job_status": job.get("status"),
            "candidate_attempt_count": candidate_attempt_count,
            "first_pass": candidate_attempt_count == 1,
            "conversation_model_name": conversation.get("name"),
            "conversation_model_calls": len(conversation.get("calls") or []),
            "skill_model_name": skill.get("name"),
            "skill_model_calls": len(skill.get("calls") or []),
            "weather_tool_success": bool(weather_evidence and weather_evidence.get("success")),
            "pending_context_cleared": artifact.get("pending_context_after_second") is None,
            "failures": list(dict.fromkeys(failures)),
        })
        trial["success"] = not trial["failures"]
    except Exception as exc:
        trial["failures"] = [f"trial result could not be aggregated: {type(exc).__name__}: {exc}"]
        trial["stderr_tail"] = process.stderr[-1500:]
    return trial


def _report(
    trials: list[dict[str, Any]],
    started_at: str,
    *,
    reanalyzed_from: str | None = None,
) -> dict[str, Any]:
    elapsed = [
        float(trial["end_to_end_latency_ms"])
        for trial in trials
        if trial.get("end_to_end_latency_ms") is not None
    ]
    success_count = sum(bool(trial.get("success")) for trial in trials)
    first_pass_count = sum(bool(trial.get("first_pass")) for trial in trials)
    report = {
        "started_at": started_at,
        "completed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "synthetic_data": True,
        "physical_voice_tested": False,
        "trial_count": len(trials),
        "success_count": success_count,
        "failure_count": len(trials) - success_count,
        "success_rate_percent": round(success_count / len(trials) * 100, 2),
        "first_pass_count": first_pass_count,
        "first_pass_rate_percent": round(first_pass_count / len(trials) * 100, 2),
        "weather_tool_success_count": sum(bool(t.get("weather_tool_success")) for t in trials),
        "pending_context_cleared_count": sum(bool(t.get("pending_context_cleared")) for t in trials),
        "skill_model_request_count": sum(int(t.get("skill_model_calls") or 0) for t in trials),
        "latency_ms": {
            "mean": round(statistics.mean(elapsed), 2) if elapsed else None,
            "median": round(statistics.median(elapsed), 2) if elapsed else None,
            "p90": _p90(elapsed),
            "min": round(min(elapsed), 2) if elapsed else None,
            "max": round(max(elapsed), 2) if elapsed else None,
        },
        "trials": trials,
    }
    if reanalyzed_from:
        report["reanalyzed_from"] = reanalyzed_from
        report["audit_note"] = (
            "This report rereads the original per-trial artifacts using the current "
            "aggregation rules. It does not trigger model calls or alter raw evidence."
        )
    return report


def _save(report: dict[str, Any], output_dir: Path) -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    trial_count = int(report["trial_count"])
    json_path = output_dir / f"weather_skill_creation_stability_{trial_count}_runs_{stamp}.json"
    markdown_path = output_dir / f"WEATHER_SKILL_CREATION_STABILITY_{trial_count}_RUNS_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    latency = dict(report["latency_ms"])
    lines = [
        f"# 天气技能创建 {trial_count} 次真实稳定性测试",
        "",
        f"- 开始时间：{report['started_at']}",
        f"- 完成时间：{report['completed_at']}",
        "- 虚构对话：‘今天天气怎么样，我出门要不要带伞？’→‘我在深圳。’",
        "- 每轮初始状态：独立临时数据库，0 个动态技能",
        f"- 最终创建和两轮闭环成功：{report['success_count']}/{trial_count} ({report['success_rate_percent']:.2f}%)",
        f"- 首候选直接通过：{report['first_pass_count']}/{trial_count} ({report['first_pass_rate_percent']:.2f}%)",
        f"- Open-Meteo 工具成功：{report['weather_tool_success_count']}/{trial_count}",
        f"- 待完成上下文执行后清除：{report['pending_context_cleared_count']}/{trial_count}",
        f"- 独立技能模型请求总数：{report['skill_model_request_count']}",
        f"- 端到端均值：{float(latency['mean'] or 0) / 1000:.3f} 秒；中位数：{float(latency['median'] or 0) / 1000:.3f} 秒；P90：{float(latency['p90'] or 0) / 1000:.3f} 秒",
        "",
        "| 轮次 | 结果 | 首候选通过 | 技能模型请求 | 首轮(s) | 补地点后(s) | 总时延(s) | Open-Meteo | 上下文清理 | 单轮报告 |",
        "|---:|---|---|---:|---:|---:|---:|---|---|---|",
    ]
    for trial in report["trials"]:
        lines.append(
            f"| {trial['trial']} | {'通过' if trial['success'] else '失败'} | "
            f"{'是' if trial.get('first_pass') else '否'} | {trial.get('skill_model_calls', 0)} | "
            f"{float(trial.get('first_turn_latency_ms') or 0) / 1000:.3f} | "
            f"{float(trial.get('second_turn_latency_ms') or 0) / 1000:.3f} | "
            f"{float(trial.get('end_to_end_latency_ms') or 0) / 1000:.3f} | "
            f"{'成功' if trial.get('weather_tool_success') else '失败'} | "
            f"{'已清除' if trial.get('pending_context_cleared') else '未清除'} | "
            f"{Path(str(trial.get('markdown_artifact') or '')).name or '-'} |"
        )
    lines.extend([
        "",
        "每轮的完整对话、工具证据、模型调用和失败原因保存在对应单轮报告中。本汇总只统计真实模型在隔离环境下的工程表现；不测试物理语音，也不构成生产可靠性或医疗有效性证明。",
        "",
    ])
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({
        "completed": True,
        "success_count": report["success_count"],
        "failure_count": report["failure_count"],
        "success_rate_percent": report["success_rate_percent"],
        "first_pass_count": report["first_pass_count"],
        "weather_tool_success_count": report["weather_tool_success_count"],
        "pending_context_cleared_count": report["pending_context_cleared_count"],
        "latency_ms": report["latency_ms"],
        "json_path": str(json_path),
        "markdown_path": str(markdown_path),
    }, ensure_ascii=False), flush=True)
    return 0 if report["success_count"] == report["trial_count"] else 1


def _reanalyze(source_path: Path) -> int:
    source = json.loads(source_path.read_text(encoding="utf-8"))
    trials: list[dict[str, Any]] = []
    for prior in source.get("trials", []):
        child = {
            "json_path": prior.get("artifact"),
            "markdown_path": prior.get("markdown_artifact"),
            "failures": [],
        }
        process = subprocess.CompletedProcess(
            args=[],
            returncode=int(prior.get("process_exit_code") or 0),
            stdout=json.dumps(child, ensure_ascii=False),
            stderr="",
        )
        trial = _summarize_trial(int(prior["trial"]), process)
        trial["wall_elapsed_ms"] = prior.get("wall_elapsed_ms")
        trials.append(trial)
    return _save(
        _report(
            trials,
            str(source.get("started_at") or ""),
            reanalyzed_from=str(source_path),
        ),
        source_path.parent,
    )


def main() -> int:
    trial_count = DEFAULT_TRIAL_COUNT
    if len(sys.argv) == 3 and sys.argv[1] == "--reanalyze":
        return _reanalyze(Path(sys.argv[2]).resolve())
    if len(sys.argv) == 3 and sys.argv[1] == "--trials":
        trial_count = int(sys.argv[2])
        if not 1 <= trial_count <= 100:
            raise SystemExit("--trials must be between 1 and 100")
    elif len(sys.argv) != 1:
        raise SystemExit(
            "usage: live_weather_skill_creation_stability.py [--trials COUNT] | --reanalyze REPORT"
        )
    project_root = Path(__file__).resolve().parents[1]
    output_dir = project_root / "test_artifacts" / "weather"
    output_dir.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment["PYTHONPATH"] = "src"
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    trials: list[dict[str, Any]] = []
    for index in range(1, trial_count + 1):
        started = time.perf_counter()
        process = subprocess.run(
            [sys.executable, "scripts/run_weather_live_smoke.py", "--output-dir", str(output_dir)],
            cwd=project_root,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        trial = _summarize_trial(index, process)
        trial["wall_elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        trials.append(trial)
        print(json.dumps({
            "trial": index,
            "success": trial["success"],
            "end_to_end_latency_ms": trial.get("end_to_end_latency_ms"),
            "skill_model_calls": trial.get("skill_model_calls"),
            "failures": trial["failures"],
        }, ensure_ascii=False), flush=True)
    return _save(_report(trials, started_at), output_dir)


if __name__ == "__main__":
    raise SystemExit(main())
