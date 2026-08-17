"""Live test for background capability creation, hot use, persistence, and voice delivery."""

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
        self.events: list[dict[str, object]] = []
        self._lock = threading.Lock()

    def speak(self, text: str) -> None:
        with self._lock:
            self.events.append({"at": time.time(), "text": text})

    def snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self.events)

    def contains(self, marker: str) -> bool:
        return any(marker in str(item["text"]) for item in self.snapshot())


def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def main() -> int:
    output_dir = Path("test_artifacts/dynamic_capabilities").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    dialogue: list[dict[str, object]] = []
    voice = RecordingVoiceOutput()

    with tempfile.TemporaryDirectory() as directory:
        db_path = Path(directory) / "dynamic_capability.db"
        agent = create_default_agent(db_path, voice_output=voice)
        try:
            session_id = None

            def talk(prompt: str, required: tuple[str, ...] = ()):
                nonlocal session_id
                started = time.perf_counter()
                result = agent.run(
                    AgentRequest(prompt, user_id="synthetic_dynamic_user", session_id=session_id, source="voice")
                )
                elapsed = round((time.perf_counter() - started) * 1000, 2)
                session_id = result.session_id
                turn_failures = [f"missing={marker}" for marker in required if marker not in result.answer]
                failures.extend(f"turn {len(dialogue) + 1}: {item}" for item in turn_failures)
                dialogue.append({
                    "turn": len(dialogue) + 1,
                    "prompt": prompt,
                    "answer": result.answer,
                    "intent": result.intent.value,
                    "elapsed_ms": elapsed,
                    "evidence": [item.data for item in result.evidence],
                    "validation_failures": turn_failures,
                })
                time.sleep(1.5)
                return result

            first = talk("2秒后提醒我喝水", ("后台", "语音"))
            if first.evidence[0].data.get("delivery") != "capability_building":
                failures.append("first reminder did not start capability build")
            if not agent.capabilities.wait_for_idle():
                failures.append("capability build did not finish")
            if not wait_until(lambda: voice.contains("已经创建好了")):
                failures.append("missing capability-created voice notification")
            if not wait_until(lambda: voice.contains("现在该喝水了"), 4.0):
                failures.append("first scheduled voice reminder did not fire")

            second = talk("2秒后提醒我测血压", ("安排", "提醒"))
            if second.evidence[0].data.get("delivery") != "scheduled":
                failures.append("hot capability was not used by second reminder")
            talk("把现在的提醒都告诉我", ("喝水", "测血压"))
            if not wait_until(lambda: voice.contains("现在该测血压了"), 4.0):
                failures.append("second scheduled voice reminder did not fire")

            failed_job_id = agent.request_capability_extension(
                user_id="synthetic_dynamic_user",
                requirement="生成任意代码控制家中设备",
                capability_name="unsafe_device_control",
                template_name="python_code",
                config={"code": "untrusted()"},
            )
            if not agent.capabilities.wait_for_idle():
                failures.append("failed capability job did not finish")
            failed_job = agent.repository.get_capability_job(failed_job_id)
            if not failed_job or failed_job["status"] != "failed":
                failures.append("unapproved capability did not fail closed")
            if not wait_until(lambda: voice.contains("没有创建成功")):
                failures.append("missing capability-failed voice notification")

            active_before_restart = agent.repository.list_active_capabilities()
            events_before_restart = agent.repository.list_scheduled_events("synthetic_dynamic_user")
        finally:
            agent.close()

        # Persistence is an additional check: the already-created declarative capability
        # is loaded immediately by a new process and does not need to be rebuilt.
        restarted = create_default_agent(db_path, voice_output=voice)
        try:
            result = restarted.run(
                AgentRequest("2秒后提醒我活动一下肩膀", user_id="synthetic_dynamic_user", source="voice")
            )
            dialogue.append({
                "turn": len(dialogue) + 1,
                "prompt": "[重建智能体进程后] 2秒后提醒我活动一下肩膀",
                "answer": result.answer,
                "intent": result.intent.value,
                "elapsed_ms": round(result.latency_ms, 2),
                "evidence": [item.data for item in result.evidence],
                "validation_failures": [],
            })
            if result.evidence[0].data.get("delivery") != "scheduled":
                failures.append("persisted capability was rebuilt instead of hot-loaded")
            if not wait_until(lambda: voice.contains("现在该活动一下肩膀了"), 4.0):
                failures.append("reminder after capability reload did not fire")
            notifications = restarted.get_notifications("synthetic_dynamic_user")
            jobs = [
                restarted.repository.get_capability_job(str(data["capability_job_id"]))
                for item in dialogue
                if item.get("evidence")
                for data in item["evidence"]
                if isinstance(data, dict) and data.get("capability_job_id")
            ]
        finally:
            restarted.close()

    report = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "synthetic_data": True,
        "summary": {
            "dialogue_turns": len(dialogue),
            "voice_events": len(voice.snapshot()),
            "failure_count": len(failures),
        },
        "failures": failures,
        "dialogue": dialogue,
        "voice_events": voice.snapshot(),
        "active_capabilities_before_restart": active_before_restart,
        "scheduled_events_before_restart": events_before_restart,
        "capability_jobs": [job for job in jobs if job],
        "notifications": notifications,
    }
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"dynamic_capability_{stamp}.json"
    md_path = output_dir / f"dynamic_capability_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 运行时能力扩展与语音通知真实测试", "", "> 全部数据均为虚构测试数据。", ""]
    for item in dialogue:
        lines.extend([
            f"## 第{item['turn']}轮", "",
            f"**老人：** {item['prompt']}", "",
            f"**智能体：** {item['answer']}", "",
            f"意图：{item['intent']}；延迟：{item['elapsed_ms']} ms", "",
        ])
    lines.extend(["## 后台语音事件", ""])
    lines.extend(f"- {item['text']}" for item in voice.snapshot())
    if failures:
        lines.extend(["", "## 验证失败", ""] + [f"- {item}" for item in failures])
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({
        "summary": report["summary"],
        "failures": failures,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
