"""Run twenty isolated, synthetic capability-creation trials with real configured models."""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from smartcare_agent import AgentRequest
from smartcare_agent.agent import CareAgent
from smartcare_agent.config import load_settings
from smartcare_agent.model_gateway import OpenAICompatibleModel, TextModel
from smartcare_agent.storage import HealthRepository
from smartcare_agent.tools import create_health_tool_registry


CASES: list[dict[str, Any]] = [
    {
        "id": "R01",
        "kind": "reminder",
        "prompt": "五分钟后提醒我喝水",
        "expected_title": "喝水",
    },
    {
        "id": "R02",
        "kind": "reminder",
        "prompt": "晚上7点钟提醒我下楼散步",
        "expected_title": "下楼散步",
    },
    {
        "id": "R03",
        "kind": "reminder",
        "prompt": "明天早上8点提醒我吃早饭",
        "expected_title": "吃早饭",
    },
    {
        "id": "R04",
        "kind": "reminder",
        "prompt": "每天晚上9点提醒我关窗",
        "expected_title": "关窗",
    },
    {
        "id": "R05",
        "kind": "reminder",
        "prompt": "2小时后提醒我给女儿打电话",
        "expected_title": "给女儿打电话",
    },
    {
        "id": "R06",
        "kind": "reminder",
        "prompt": "每隔2小时提醒我活动一下",
        "expected_title": "活动一下",
    },
    {
        "id": "S07",
        "kind": "checklist",
        "prompt": "请帮我创建一个出门清单",
        "turns": ["把钥匙加入出门清单", "查看出门清单还有什么"],
        "expect_all": ["钥匙"],
    },
    {
        "id": "S08",
        "kind": "checklist",
        "prompt": "我想建立复诊资料清单",
        "turns": ["把身份证加入复诊资料清单", "看看复诊资料清单还有什么"],
        "expect_all": ["身份证"],
    },
    {
        "id": "S09",
        "kind": "counter",
        "prompt": "以后请帮我统计每天喝水次数",
        "turns": ["我今天喝了两杯水", "今天喝水多少次"],
        "expect_all": ["2", "次"],
    },
    {
        "id": "S10",
        "kind": "counter",
        "prompt": "请帮我记录今天散步次数",
        "turns": ["我刚散步一次", "今天散步几次"],
        "expect_all": ["1", "次"],
    },
    {
        "id": "W11",
        "kind": "workflow",
        "prompt": "请增加一个家庭物品位置功能，能记住东西放在哪里，以后可以问您。",
        "turns": ["钥匙放在玄关抽屉", "钥匙放在哪里"],
        "expect_all": ["钥匙", "玄关抽屉"],
    },
    {
        "id": "W12",
        "kind": "workflow",
        "prompt": "请增加一个随手记功能，能保存我说的日常小事，以后询问时再告诉我。",
        "turns": ["请记一下，我今天给阳台的花浇水了", "告诉我之前记的日常小事"],
        "expect_all": ["阳台", "浇水"],
    },
    {
        "id": "W13",
        "kind": "workflow",
        "prompt": "请创建一个访客留言功能，能逐条记住谁来过和留下的话，也能以后一起查看。",
        "turns": ["记一下，王阿姨来过，说周末再来看我", "看看之前的访客留言"],
        "expect_all": ["王阿姨", "周末"],
    },
    {
        "id": "W14",
        "kind": "workflow",
        "prompt": "请新增一个家庭约定功能，可以保存家里商量好的小约定，并在我询问时列出来。",
        "turns": ["记下家庭约定：晚饭后一起散步", "告诉我保存过的家庭约定"],
        "expect_all": ["晚饭后", "散步"],
    },
    {
        "id": "W15",
        "kind": "workflow",
        "prompt": "请增加一个开心事记录功能，让我记下每天值得高兴的小事，以后可以回顾。",
        "turns": ["记一件开心事：今天孙女给我打电话了", "让我回顾之前的开心事"],
        "expect_all": ["孙女", "打电话"],
    },
    {
        "id": "W16",
        "kind": "workflow",
        "prompt": "请开发一个物品借出记录功能，能保存我把什么借给了谁，之后可以查询全部记录。",
        "turns": ["记一下，我把雨伞借给了李叔叔", "查看之前的物品借出记录"],
        "expect_all": ["雨伞", "李叔叔"],
    },
    {
        "id": "W17",
        "kind": "workflow",
        "prompt": "请实现一个复诊问题记录功能，平时保存我想咨询医生的问题，复诊前可以一起查看。",
        "turns": ["记下一个复诊问题：最近睡觉容易醒", "查看我准备的复诊问题"],
        "expect_all": ["睡觉", "容易醒"],
    },
    {
        "id": "W18",
        "kind": "workflow",
        "prompt": "请增加一个老照片故事功能，可以保存我讲的照片故事，以后想听时再列出来。",
        "turns": ["保存一个照片故事：这是我第一次去北京时拍的", "告诉我之前保存的照片故事"],
        "expect_all": ["第一次", "北京"],
    },
    {
        "id": "W19",
        "kind": "workflow",
        "prompt": "请新增一个养花记录功能，能逐条保存浇水换盆这些小事，也能查看历史。",
        "turns": ["记下养花记录：今天给兰花换盆了", "查看以前的养花记录"],
        "expect_all": ["兰花", "换盆"],
    },
    {
        "id": "W20",
        "kind": "workflow",
        "prompt": "请创建一个来电备忘功能，能保存谁打过电话和说了什么，以后可以查询。",
        "turns": ["记下来电备忘：女儿说晚上八点再打来", "查看之前的来电备忘"],
        "expect_all": ["女儿", "晚上八点"],
    },
]


class TimedModel:
    def __init__(self, role: str, name: str, delegate: TextModel):
        self.role = role
        self.name = name
        self.delegate = delegate
        self.calls: list[dict[str, Any]] = []

    def complete(self, system: str, user: str) -> str | None:
        started = time.perf_counter()
        purpose = "other"
        if "受限声明式技能合成器" in system:
            purpose = "workflow_synthesis"
        elif "陪伴技能体验共创伙伴" in system:
            purpose = "experience_review"
        elif "已安装技能的受限意图选择器" in system:
            purpose = "installed_skill_selection"
        elif "已安装技能的受限语义解释器" in system:
            purpose = "reminder_semantic_interpretation"
        elif "提醒表达伙伴" in system:
            purpose = "reminder_expression"
        elif "只负责把已经核验的工具结果" in system:
            purpose = "grounded_response_polish"
        call: dict[str, Any] = {"role": self.role, "model": self.name, "purpose": purpose}
        try:
            answer = self.delegate.complete(system, user)
            call["returned"] = answer is not None
            return answer
        except Exception as exc:
            call["returned"] = False
            call["exception_type"] = type(exc).__name__
            raise
        finally:
            call["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
            self.calls.append(call)


def _extract_job_id(result: Any) -> str:
    direct = str(result.memory_updates.get("capability_job_id") or "")
    if direct:
        return direct
    for item in result.evidence:
        job_id = str(item.data.get("capability_job_id") or "")
        if job_id:
            return job_id
    return ""


def _is_dynamic_use(result: Any) -> bool:
    return any(call.name == "dynamic_capability_runtime" for call in result.tool_calls)


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return round(ordered[index], 2)


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"smartcare_{case['id'].lower()}_") as directory:
        db_path = Path(directory) / "trial.db"
        settings = load_settings(db_path)
        conversation_configured = bool(
            settings.model_api_base and settings.model_api_key and settings.model_name
        )
        skill_configured = bool(
            settings.skill_model_api_base and settings.skill_model_api_key and settings.skill_model_name
        )
        if not conversation_configured:
            raise RuntimeError("普通模型配置不完整，无法执行真实20轮测试")
        conversation_model = TimedModel(
            "conversation",
            settings.model_name,
            OpenAICompatibleModel(
                settings.model_api_base,
                settings.model_api_key,
                settings.model_name,
                thinking_mode="disabled",
            ),
        )
        skill_fallback = not skill_configured
        if skill_configured:
            skill_model: TextModel = TimedModel(
                "skill",
                settings.skill_model_name,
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
        else:
            skill_model = conversation_model
        repository = HealthRepository(db_path)
        agent = CareAgent(
            settings,
            repository,
            create_health_tool_registry(),
            conversation_model,
            skill_model=skill_model,
        )
        started = time.perf_counter()
        result = None
        job_id = ""
        job = None
        events: list[dict[str, Any]] = []
        turns: list[dict[str, Any]] = []
        active: list[dict[str, Any]] = []
        reminders: list[dict[str, Any]] = []
        scheduled: list[dict[str, Any]] = []
        try:
            user_id = f"skill_creation_{case['id'].lower()}"
            result = agent.run(AgentRequest(case["prompt"], user_id=user_id, source="dashboard"))
            job_id = _extract_job_id(result)
            job = repository.get_capability_job(job_id) if job_id else None
            events = repository.list_capability_build_events(job_id) if job_id else []
            active = repository.list_active_capabilities()
            reminders = repository.list_reminders(user_id)
            scheduled = repository.list_scheduled_events(user_id)
            if not job_id:
                failures.append("没有创建能力任务")
            if not job or job.get("status") != "completed":
                failures.append("能力任务未进入completed")
            if not active:
                failures.append("没有热加载任何能力")

            if case["kind"] == "reminder":
                if not scheduled:
                    failures.append("提醒没有写入调度账本")
                if not reminders:
                    failures.append("提醒没有写入结构化记录")
                elif str(reminders[0].get("title")) != case["expected_title"]:
                    failures.append(
                        f"提醒事项不准确：{reminders[0].get('title')} != {case['expected_title']}"
                    )
            if case["kind"] == "workflow":
                required = {
                    "analyze_requirement",
                    "search_tools",
                    "synthesize_workflow",
                    "sandbox_test",
                    "permission_security_scan",
                    "model_quality_review",
                    "hot_load",
                }
                completed = {
                    str(item.get("stage"))
                    for item in events
                    if item.get("status") in {"completed", "ready"}
                }
                missing = sorted(required - completed)
                if missing:
                    failures.append("缺少构建阶段：" + ",".join(missing))

            for text in case.get("turns", []):
                use_started = time.perf_counter()
                used = agent.run(AgentRequest(text, user_id=user_id, source="dashboard"))
                turns.append({
                    "user": text,
                    "assistant": used.answer,
                    "elapsed_ms": round((time.perf_counter() - use_started) * 1000, 2),
                    "dynamic_capability_used": _is_dynamic_use(used),
                })
            if turns:
                if not all(item["dynamic_capability_used"] for item in turns):
                    failures.append("创建后至少一轮没有命中动态能力")
                final_answer = str(turns[-1]["assistant"])
                for marker in case.get("expect_all", []):
                    if marker not in final_answer:
                        failures.append(f"创建后查询缺少关键内容：{marker}")
        except Exception as exc:
            failures.append(f"未捕获异常：{type(exc).__name__}: {exc}")
        finally:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            agent.close()

        skill_calls = skill_model.calls if isinstance(skill_model, TimedModel) else []
        failed_events = [
            {"stage": item.get("stage"), "detail": item.get("detail", {})}
            for item in events
            if item.get("status") == "failed"
        ]
        return {
            "id": case["id"],
            "kind": case["kind"],
            "prompt": case["prompt"],
            "passed": not failures,
            "failures": failures,
            "elapsed_ms": elapsed_ms,
            "answer": result.answer if result else "",
            "job_id": job_id,
            "job_status": job.get("status") if job else "missing",
            "job_error": job.get("error") if job else None,
            "active_capabilities": [
                {
                    "name": item.get("name"),
                    "template_name": item.get("template_name"),
                    "version": item.get("version"),
                }
                for item in active
            ],
            "build_events": events,
            "failed_events": failed_events,
            "turns": turns,
            "reminder_titles": [item.get("title") for item in reminders],
            "scheduled_statuses": [item.get("status") for item in scheduled],
            "model_usage": {
                "conversation_model": settings.model_name,
                "conversation_thinking_mode": "disabled",
                "conversation_calls": conversation_model.calls,
                "skill_model": settings.skill_model_name,
                "skill_model_thinking_mode": "enabled",
                "skill_model_json_mode": True,
                "skill_model_streaming": True,
                "skill_model_configured": skill_configured,
                "skill_model_fallback": skill_fallback,
                "skill_calls": skill_calls,
            },
        }


def _write_checkpoint(output_dir: Path, results: list[dict[str, Any]]) -> Path:
    checkpoint_path = output_dir / "skill_creation_20x_checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "synthetic_data": True,
                "secret_values_included": False,
                "completed": len(results),
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return checkpoint_path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--case",
        action="append",
        dest="case_ids",
        help="Only run the given case id; may be repeated.",
    )
    args = parser.parse_args()
    output_dir = Path("test_artifacts/skill_creation_20x").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    selected_cases = [
        case for case in CASES
        if not args.case_ids or case["id"] in set(args.case_ids)
    ]
    if args.case_ids and len(selected_cases) != len(set(args.case_ids)):
        known = {case["id"] for case in selected_cases}
        missing = sorted(set(args.case_ids) - known)
        raise SystemExit("unknown case id: " + ",".join(missing))
    results: list[dict[str, Any]] = []
    checkpoint_path = output_dir / "skill_creation_20x_checkpoint.json"
    for index, case in enumerate(selected_cases, start=1):
        trial = run_case(case)
        results.append(trial)
        checkpoint_path = _write_checkpoint(output_dir, results)
        print(json.dumps({
            "progress": f"{index}/{len(selected_cases)}",
            "id": trial["id"],
            "kind": trial["kind"],
            "passed": trial["passed"],
            "elapsed_ms": trial["elapsed_ms"],
            "failures": trial["failures"],
            "job_error": trial["job_error"],
            "failed_stages": [item["stage"] for item in trial["failed_events"]],
            "checkpoint_path": str(checkpoint_path),
        }, ensure_ascii=False), flush=True)

    workflow_results = [item for item in results if item["kind"] == "workflow"]
    invalid_activated = 0
    recovered_after_revision = 0
    for item in workflow_results:
        stages = [(event.get("stage"), event.get("status")) for event in item["build_events"]]
        had_candidate_failure = any(stage == "candidate_validation" and status == "failed" for stage, status in stages)
        has_sandbox = any(stage == "sandbox_test" and status == "completed" for stage, status in stages)
        has_security = any(
            stage == "permission_security_scan" and status == "completed" for stage, status in stages
        )
        if had_candidate_failure and item["job_status"] == "completed":
            recovered_after_revision += 1
        if item["job_status"] == "completed" and not (has_sandbox and has_security):
            invalid_activated += 1

    elapsed = [float(item["elapsed_ms"]) for item in results]
    passed = [item for item in results if item["passed"]]
    job_completed = [item for item in results if item["job_status"] == "completed"]
    smoke_cases = [item for item in results if item["turns"]]
    smoke_passed = [
        item for item in smoke_cases
        if not any("创建后" in failure for failure in item["failures"])
    ]
    report = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "synthetic_data": True,
        "real_model_requests_authorized_for_this_evaluation": True,
        "secret_values_included": False,
        "summary": {
            "total": len(results),
            "fully_passed": len(passed),
            "fully_passed_rate": round(len(passed) / len(results), 4),
            "creation_completed": len(job_completed),
            "creation_completed_rate": round(len(job_completed) / len(results), 4),
            "post_creation_smoke_total": len(smoke_cases),
            "post_creation_smoke_passed": len(smoke_passed),
            "post_creation_smoke_passed_rate": round(len(smoke_passed) / len(smoke_cases), 4),
            "workflow_total": len(workflow_results),
            "recovered_after_candidate_revision": recovered_after_revision,
            "invalid_candidate_activated": invalid_activated,
            "error_promotion_rate": round(invalid_activated / len(workflow_results), 4),
            "latency_ms": {
                "min": round(min(elapsed), 2),
                "median": round(statistics.median(elapsed), 2),
                "p95": _percentile(elapsed, 0.95),
                "max": round(max(elapsed), 2),
            },
            "skill_model_fallback_count": sum(
                bool(item["model_usage"]["skill_model_fallback"]) for item in results
            ),
        },
        "results": results,
    }
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"skill_creation_20x_{stamp}.json"
    md_path = output_dir / f"skill_creation_20x_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# SmartCare Agent 技能创建20轮独立真实模型评测",
        "",
        "> 全部为虚构生活任务；报告不包含任何API Key或其他密钥值。",
        "",
        f"- 完整通过：{len(passed)}/{len(results)}",
        f"- 创建完成：{len(job_completed)}/{len(results)}",
        f"- 创建后使用通过：{len(smoke_passed)}/{len(smoke_cases)}",
        f"- 无效候选错误晋级：{invalid_activated}/{len(workflow_results)}",
        f"- 独立技能模型回退：{report['summary']['skill_model_fallback_count']}/{len(results)}",
        f"- 时延中位数：{report['summary']['latency_ms']['median']} ms",
        f"- 时延P95：{report['summary']['latency_ms']['p95']} ms",
        "",
        "## 每轮结果",
        "",
        "| 轮次 | 类型 | 创建终态 | 完整结果 | 时延ms | 失败摘要 |",
        "|---|---|---|---:|---:|---|",
    ]
    for item in results:
        failure = "；".join(item["failures"]) or "-"
        lines.append(
            f"| {item['id']} | {item['kind']} | {item['job_status']} | "
            f"{'通过' if item['passed'] else '失败'} | {item['elapsed_ms']} | {failure} |"
        )
    lines.extend(["", "## 完整虚构对话", ""])
    for item in results:
        lines.extend([
            f"### {item['id']} {item['kind']}",
            "",
            f"- 用户：{item['prompt']}",
            f"- 智能体：{item['answer']}",
        ])
        for turn in item["turns"]:
            lines.extend([
                f"- 用户：{turn['user']}",
                f"- 智能体：{turn['assistant']}",
            ])
        if item["failures"]:
            lines.append("- 失败：" + "；".join(item["failures"]))
        lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({
        "summary": report["summary"],
        "json_path": str(json_path),
        "markdown_path": str(md_path),
        "checkpoint_path": str(checkpoint_path),
    }, ensure_ascii=False, indent=2), flush=True)
    return 0 if len(passed) == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
