from __future__ import annotations

import argparse
import json
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from smartcare_agent import AgentRequest
from smartcare_agent.agent import CareAgent
from smartcare_agent.capabilities import PENDING_DIALOGUE_STATE_KEY
from smartcare_agent.config import load_settings
from smartcare_agent.model_gateway import NullTextModel, OpenAICompatibleModel, TextModel
from smartcare_agent.storage import HealthRepository
from smartcare_agent.tools import create_health_tool_registry


class TrackedModel:
    def __init__(self, role: str, delegate: TextModel):
        self.role = role
        self.delegate = delegate
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def complete(self, system: str, user: str) -> str | None:
        started = time.perf_counter()
        response = self.delegate.complete(system, user)
        purpose = "other"
        for marker, label in (
            ("能力缺口分析伙伴", "capability_gap_analysis"),
            ("受限意图选择器", "installed_skill_intent_selection"),
            ("受限声明式技能合成器", "workflow_synthesis"),
            ("陪伴技能体验共创伙伴", "workflow_quality_review"),
            ("把已经核验的工具结果改写", "grounded_response_polish"),
            ("长期陪伴居家老人", "general_companion_response"),
        ):
            if marker in system:
                purpose = label
                break
        with self._lock:
            self.calls.append({
                "role": self.role,
                "purpose": purpose,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "returned": bool(response),
            })
        return response


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one isolated, redacted live weather dialogue")
    parser.add_argument("--db", default="")
    parser.add_argument("--output-dir", default="test_artifacts/weather")
    parser.add_argument("--user", default="synthetic_weather_context_demo")
    parser.add_argument("--location", default="深圳")
    return parser


def serialize_result(request_text: str, result: Any) -> dict[str, Any]:
    return {
        "request": request_text,
        "answer": result.answer,
        "intent": result.intent.value,
        "status": result.status,
        "session_id": result.session_id,
        "latency_ms": round(result.latency_ms, 2),
        "tool_calls": [item.name for item in result.tool_calls],
        "evidence": [
            {
                "tool_name": item.tool_name,
                "success": item.success,
                "data": item.data,
                "error": item.error,
            }
            for item in result.evidence
        ],
    }


def run(db_path: Path, args: argparse.Namespace) -> tuple[dict[str, Any], bool]:
    settings = load_settings(db_path)
    conversation_configured = bool(
        settings.model_api_base and settings.model_api_key and settings.model_name
    )
    skill_configured = bool(
        settings.skill_model_api_base
        and settings.skill_model_api_key
        and settings.skill_model_name
    )
    conversation_delegate: TextModel = NullTextModel()
    if conversation_configured:
        conversation_delegate = OpenAICompatibleModel(
            settings.model_api_base,
            settings.model_api_key,
            settings.model_name,
            thinking_mode="disabled",
        )
    conversation_model = TrackedModel("conversation", conversation_delegate)
    if skill_configured:
        skill_delegate: TextModel = OpenAICompatibleModel(
            settings.skill_model_api_base,
            settings.skill_model_api_key,
            settings.skill_model_name,
            timeout_seconds=120.0,
            json_mode=True,
            thinking_mode="enabled",
            stream_response=True,
        )
        skill_selection = "independent_skill_model"
        skill_name = settings.skill_model_name
    else:
        skill_delegate = conversation_delegate
        skill_selection = "conversation_model_fallback"
        skill_name = settings.model_name
    skill_model = TrackedModel("skill", skill_delegate)
    repository = HealthRepository(db_path)
    agent = CareAgent(
        settings,
        repository,
        create_health_tool_registry(
            weather_enabled=settings.weather_enabled,
            weather_timeout_seconds=settings.weather_timeout_seconds,
        ),
        conversation_model,
        skill_model=skill_model,
    )
    failures: list[str] = []
    try:
        active_before = repository.list_active_capabilities()
        first_text = "今天天气怎么样，我出门要不要带伞？"
        first = agent.run(AgentRequest(first_text, user_id=args.user, source="text"))
        jobs = repository.list_capability_jobs(args.user, 20)
        job = jobs[0] if jobs else None
        build_events = (
            repository.list_capability_build_events(str(job.get("id") or ""))
            if job
            else []
        )
        capability_name = str(job.get("capability_name") or "") if job else ""
        pending_after_first = (
            repository.get_capability_state(
                args.user,
                capability_name,
                PENDING_DIALOGUE_STATE_KEY,
            )
            if capability_name
            else None
        )
        second_text = f"我在{args.location}。"
        second = agent.run(AgentRequest(
            second_text,
            user_id=args.user,
            source="text",
            session_id=first.session_id,
        ))
        pending_after_second = (
            repository.get_capability_state(
                args.user,
                capability_name,
                PENDING_DIALOGUE_STATE_KEY,
            )
            if capability_name
            else None
        )
        weather_evidence = next(
            (item for item in second.evidence if item.tool_name == "get_current_weather"),
            None,
        )
        if active_before:
            failures.append("isolated database was not empty")
        if not job or job.get("status") != "completed":
            failures.append("weather capability job did not complete")
        if not any(term in first.answer for term in ("城市", "地区", "哪里", "哪儿")):
            failures.append("first turn did not ask for location")
        if not isinstance(pending_after_first, dict):
            failures.append("minimal pending context was not persisted")
        elif set(pending_after_first) != {
            "original_request", "assistant_follow_up", "expected_inputs", "session_id", "created_at"
        }:
            failures.append("pending context contained unexpected fields")
        if weather_evidence is None:
            failures.append("city follow-up did not call the weather tool")
        elif not weather_evidence.success:
            failures.append("weather tool failed: " + str(weather_evidence.error or "unknown"))
        if weather_evidence is not None and weather_evidence.success and "伞" not in second.answer:
            failures.append("final answer did not resolve the original umbrella question")
        if pending_after_second is not None:
            failures.append("pending context was not cleared after tool execution")
        report = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "synthetic_data": True,
            "secrets_redacted": True,
            "physical_voice_tested": False,
            "database_isolation": "temporary" if not args.db else "explicit_path",
            "conversation_model": {
                "configured": conversation_configured,
                "name": settings.model_name,
                "thinking_mode": "disabled",
                "calls": conversation_model.calls,
            },
            "skill_model": {
                "configured": skill_configured,
                "name": skill_name,
                "selection": skill_selection,
                "thinking_mode": "enabled" if skill_configured else "disabled_fallback",
                "calls": skill_model.calls,
            },
            "turns": [serialize_result(first_text, first), serialize_result(second_text, second)],
            "capability_job": job,
            "build_events": build_events,
            "pending_context_after_first": pending_after_first,
            "pending_context_after_second": pending_after_second,
            "failures": failures,
        }
        return report, not failures
    finally:
        agent.close()


def save_report(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"weather_context_followup_{stamp}.json"
    md_path = output_dir / f"weather_context_followup_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# 天气技能精简上下文真实两轮测试",
        "",
        "> 地点与对话均为虚构测试数据；未测试物理语音。",
        "",
    ]
    for index, turn in enumerate(report["turns"], start=1):
        lines.extend([
            f"## 第{index}轮",
            "",
            f"**用户：** {turn['request']}",
            "",
            f"**智能体：** {turn['answer']}",
            "",
            f"意图：{turn['intent']}；状态：{turn['status']}；延迟：{turn['latency_ms']} ms。",
            "",
        ])
    lines.extend([
        "## 模型调用",
        "",
        f"- 普通模型：{report['conversation_model']['name']}；调用 {len(report['conversation_model']['calls'])} 次；思考关闭。",
        f"- 技能模型：{report['skill_model']['name']}；{report['skill_model']['selection']}；调用 {len(report['skill_model']['calls'])} 次。",
        "",
        "## 结论",
        "",
        "通过。" if not report["failures"] else "未通过：" + "；".join(report["failures"]),
        "",
    ])
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, md_path


def main() -> int:
    args = build_parser().parse_args()
    if args.db:
        report, passed = run(Path(args.db).resolve(), args)
    else:
        with tempfile.TemporaryDirectory() as directory:
            report, passed = run(Path(directory) / "weather_context_followup.db", args)
    json_path, md_path = save_report(report, Path(args.output_dir).resolve())
    print(json.dumps({
        "passed": passed,
        "failures": report["failures"],
        "turns": report["turns"],
        "conversation_model_calls": len(report["conversation_model"]["calls"]),
        "skill_model_calls": len(report["skill_model"]["calls"]),
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
