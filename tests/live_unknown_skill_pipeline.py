"""Live synthetic test of model-generated declarative skill construction."""

from __future__ import annotations

import json
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent


class RecordingVoiceOutput:
    def __init__(self):
        self.messages: list[str] = []
        self._lock = threading.Lock()

    def speak(self, text: str) -> None:
        with self._lock:
            self.messages.append(text)


def main() -> int:
    output_dir = Path("test_artifacts/unknown_skill_pipeline").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    voice = RecordingVoiceOutput()

    with tempfile.TemporaryDirectory() as directory:
        agent = create_default_agent(Path(directory) / "unknown_skill.db", voice_output=voice)
        try:
            build_started = time.perf_counter()
            result = agent.run(AgentRequest(
                "请增加一个随手记功能，能保存我说的日常小事，以后我询问时再告诉我。",
                user_id="synthetic_skill_user",
                source="voice",
            ))
            build_elapsed_ms = round((time.perf_counter() - build_started) * 1000, 2)
            job_id = str(result.memory_updates.get("capability_job_id", ""))
            if not job_id:
                failures.append("unknown task did not create a capability job")
            job = agent.repository.get_capability_job(job_id) if job_id else None
            events = agent.repository.list_capability_build_events(job_id) if job_id else []
            active = agent.repository.list_active_capabilities()
            if not job or job["status"] != "completed":
                failures.append("real model workflow was not activated")
            expected_stages = {
                "analyze_requirement", "search_tools", "synthesize_workflow",
                "sandbox_test", "permission_security_scan", "model_quality_review", "hot_load",
            }
            actual_stages = {item["stage"] for item in events if item["status"] in {"completed", "ready"}}
            missing = expected_stages - actual_stages
            if missing:
                failures.append("missing build stages: " + ", ".join(sorted(missing)))
            dialogue: list[dict[str, object]] = []
            if job and job["status"] == "completed":
                save_started = time.perf_counter()
                saved = agent.run(AgentRequest(
                    "请记一下，我今天给阳台的花浇水了。",
                    user_id="synthetic_skill_user",
                    source="voice",
                ))
                dialogue.append({
                    "user": "请记一下，我今天给阳台的花浇水了。",
                    "assistant": saved.answer,
                    "elapsed_ms": round((time.perf_counter() - save_started) * 1000, 2),
                })
                query_started = time.perf_counter()
                queried = agent.run(AgentRequest(
                    "告诉我之前记的日常小事。",
                    user_id="synthetic_skill_user",
                    source="voice",
                ))
                dialogue.append({
                    "user": "告诉我之前记的日常小事。",
                    "assistant": queried.answer,
                    "elapsed_ms": round((time.perf_counter() - query_started) * 1000, 2),
                })
                if not any(marker in saved.answer for marker in ("记下", "记住", "保存")):
                    failures.append("generated skill did not handle note storage")
                if "阳台" not in queried.answer or "浇水" not in queried.answer:
                    failures.append("generated skill did not retrieve the stored note")
            report = {
                "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "synthetic_data": True,
                "model_usage": {
                    "conversation_model": agent.settings.model_name,
                    "conversation_thinking_mode": "disabled",
                    "skill_model": agent.settings.skill_model_name,
                    "skill_model_thinking_mode": "enabled",
                    "skill_model_json_mode": True,
                    "independent_skill_model_configured": bool(
                        agent.settings.skill_model_api_base
                        and agent.settings.skill_model_api_key
                        and agent.settings.skill_model_name
                    ),
                    "skill_model_fallback": (
                        agent.capabilities.workflow_synthesizer.model is agent.responder.model
                    ),
                    "synthesis_response_received": any(
                        item["stage"] == "synthesize_workflow" and item["status"] == "completed"
                        for item in events
                    ),
                },
                "build_elapsed_ms": build_elapsed_ms,
                "request": result.answer,
                "job": job,
                "build_events": events,
                "active_capabilities": active,
                "voice_events": list(voice.messages),
                "dialogue": dialogue,
                "failures": failures,
            }
        finally:
            agent.close()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"unknown_skill_pipeline_{stamp}.json"
    md_path = output_dir / f"unknown_skill_pipeline_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# 未知任务声明式技能真实构建测试",
        "",
        "> 所有内容均为虚构测试数据。",
        "",
        f"**智能体首轮回复：** {report['request']}",
        "",
        f"**构建状态：** {report['job']['status'] if report['job'] else 'missing'}",
        "",
        f"**构建耗时：** {report['build_elapsed_ms']} ms",
        "",
        f"**模型状态：** 普通模型={report['model_usage']['conversation_model']}（思考关闭）；"
        f"技能模型={report['model_usage']['skill_model']}（思考开启、JSON模式）；"
        f"回退普通模型={report['model_usage']['skill_model_fallback']}；"
        f"收到技能模型合成结果={report['model_usage']['synthesis_response_received']}",
        "",
        "## 构建阶段",
        "",
    ]
    lines.extend(f"- {item['stage']}: {item['status']}" for item in report["build_events"])
    lines.extend(["", "## 语音事件", ""])
    lines.extend(f"- {item}" for item in report["voice_events"])
    lines.extend(["", "## 热加载后真实使用", ""])
    for item in report["dialogue"]:
        lines.extend([
            f"- 用户：{item['user']}",
            f"  - 智能体：{item['assistant']}",
            f"  - 耗时：{item['elapsed_ms']} ms",
        ])
    if failures:
        lines.extend(["", "## 失败", ""] + [f"- {item}" for item in failures])
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({
        "status": report["job"]["status"] if report["job"] else "missing",
        "failure_count": len(failures),
        "failures": failures,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
