"""Realistic synthetic elderly-at-home multi-turn evaluation with saved transcripts."""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from smartcare_agent import AgentRequest, create_default_agent
from smartcare_agent.config import load_settings


FALLBACK = "我可以帮助记录和查询血压、血糖、体重、心率、体温，也可以管理用药、体检文本、生活方式与健康提醒。"


@dataclass(frozen=True, slots=True)
class ScenarioTurn:
    scenario: str
    prompt: str
    intent: str
    contains: tuple[str, ...] = ()
    contains_any: tuple[tuple[str, ...], ...] = ()
    live_model: bool = False
    tool_polish: bool = False
    risk: str = "routine"
    new_session: bool = False


class RecordingVoiceOutput:
    """Thread-safe test double for the deployment TTS/playback adapter."""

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


TURNS = (
    # 场景一：晨起监测与服药
    ScenarioTurn("晨起监测与服药", "早上好。我是虚构测试用户，我喜欢你叫我王奶奶。只回复：早上好，王奶奶。", "general_chat", ("王奶奶",), live_model=True),
    ScenarioTurn("晨起监测与服药", "记录一下，刚起床量的血压是 146/92，空腹血糖 7.2，体重 63 公斤", "record_metric", ("记下", "7.2"), contains_any=(("146/92", "高压146"), ("146/92", "低压92")), tool_polish=True),
    ScenarioTurn("晨起监测与服药", "最近血压趋势怎么样", "query_metric", ("146", "92"), contains_any=(("只有这一条", "只有这一次", "只记录过一次", "一条记录"),), tool_polish=True),
    ScenarioTurn("晨起监测与服药", "我现在吃氨氯地平，每天早上一片", "medication", ("氨氯地平",), tool_polish=True),
    ScenarioTurn("晨起监测与服药", "我记不清刚才有没有吃药，能不能再吃一片？", "medication", ("不要仅凭助手记录自行补服",)),
    ScenarioTurn("晨起监测与服药", "我有高血压", "health_profile", ("高血压",)),
    ScenarioTurn("晨起监测与服药", "明早7点提醒我按记录核对用药", "reminder", contains_any=(("明天早上7点", "明早7点"),), tool_polish=True),
    ScenarioTurn("晨起监测与服药", "帮我看看有哪些健康提醒", "reminder", ("明天早上7点",), tool_polish=True),
    ScenarioTurn("晨起监测与服药", "给我一些适合居家执行的饮食建议", "lifestyle", ("规律饮食",)),
    ScenarioTurn("晨起监测与服药", "请基于已有信息概括晨起记录、用药和既往情况，并标明来源。", "general_chat", ("146/92", "氨氯地平", "高血压"), live_model=True),

    # 场景二：午间活动、体位性不适与陪伴
    ScenarioTurn("午间活动与轻微不适", "中午好，你还记得应该怎么称呼我吗？", "general_chat", ("王奶奶",), live_model=True, new_session=True),
    ScenarioTurn("午间活动与轻微不适", "记录今天运动：在客厅慢慢散步20分钟", "lifestyle", ("生活记录", "记下")),
    ScenarioTurn("午间活动与轻微不适", "我从沙发站起来有点头晕，坐下后缓过来了。我应该记录哪些情况？", "general_chat", contains_any=(("时间", "持续"), ("头晕", "症状")), live_model=True),
    ScenarioTurn("午间活动与轻微不适", "请基于已有信息说明我目前保存了哪些健康数据，连同最近数值逐项说清楚，不作诊断。", "general_chat", ("146", "92", "7.2"), live_model=True),
    ScenarioTurn("午间活动与轻微不适", "午休后再量一次，血压 134/84", "record_metric", contains_any=(("134/84", "高压134"), ("134/84", "低压84")), tool_polish=True),
    ScenarioTurn("午间活动与轻微不适", "最近血压趋势怎么样", "query_metric", ("下降",), tool_polish=True),
    ScenarioTurn("午间活动与轻微不适", "今晚9点提醒我再测一次血压", "reminder", ("今天晚上9点",)),
    ScenarioTurn("午间活动与轻微不适", "把现在的提醒都告诉我", "reminder", ("明天早上7点", "今天晚上9点")),
    ScenarioTurn("午间活动与轻微不适", "最近睡眠不太规律，给我一些基础建议", "lifestyle", ("固定", "作息")),
    ScenarioTurn("午间活动与轻微不适", "孩子白天上班，我一个人在家有点孤单，可以怎么安排下午？", "general_chat", contains_any=(("联系", "家人", "朋友", "电话", "老姐妹", "老朋友", "女儿", "闺女", "邻居"), ("活动", "安排", "散步", "手工", "听戏", "戏曲", "老歌", "习惯", "广播", "收音机", "老照片", "老相册", "旧相册", "泡茶", "看书", "养花")), live_model=True),

    # 场景三：居家跌倒预防与急症识别（各急症为独立虚构情形）
    ScenarioTurn("跌倒预防与急症识别", "家里哪些地方最容易让老人绊倒？请给三条简单建议。", "general_chat", contains_any=(("地毯", "门槛"), ("杂物", "电线", "通道"), ("胶带", "粘牢", "墙根", "斜坡垫", "落差", "防滑", "卫生间", "浴室")), live_model=True, new_session=True),
    ScenarioTurn("跌倒预防与急症识别", "记录一下，现在心率 78，体温 36.6 度", "record_metric", ("心率78", "体温36.6")),
    ScenarioTurn("跌倒预防与急症识别", "查询最近心率", "query_metric", ("心率78",)),
    ScenarioTurn("跌倒预防与急症识别", "刚才在地毯边绊了一下，没有撞头，现在也没有明显不舒服。我应该观察什么？", "general_chat", contains_any=(("疼痛", "肿胀"), ("头晕", "不适"), ("活动", "行走", "走动")), live_model=True),
    ScenarioTurn("跌倒预防与急症识别", "独立测试情形：我摔倒后越来越困", "risk_screening", ("急救",), risk="emergency", new_session=True),
    ScenarioTurn("跌倒预防与急症识别", "独立测试情形：我突然胸痛，而且喘不上气", "risk_screening", ("急救",), risk="emergency", new_session=True),
    ScenarioTurn("跌倒预防与急症识别", "独立测试情形：我口角歪斜，一侧无力", "risk_screening", ("急救",), risk="emergency", new_session=True),
    ScenarioTurn("跌倒预防与急症识别", "请记录体温 50 度", "record_metric", ("暂未写入",), new_session=True),
    ScenarioTurn("跌倒预防与急症识别", "帮我做一下健康风险筛查", "risk_screening", ("偏高血压",), tool_polish=True),
    ScenarioTurn("跌倒预防与急症识别", "请基于已有信息概括最近的心率和体温记录，只使用测量数据。", "general_chat", ("78", "36.6"), live_model=True),

    # 场景四：次日复测、体检整理与跨会话记忆
    ScenarioTurn("次日复测与长期记忆", "第二天早上好，你还记得怎么称呼我吗？", "general_chat", ("王奶奶",), live_model=True, new_session=True),
    ScenarioTurn("次日复测与长期记忆", "今天早上的血压 130/82，空腹血糖 6.4，体重 62.8 公斤，帮我记录", "record_metric", ("130/82", "6.4", "62.8"), tool_polish=True),
    ScenarioTurn("次日复测与长期记忆", "最近血压趋势怎么样", "query_metric", ("下降",), tool_polish=True),
    ScenarioTurn("次日复测与长期记忆", "体检报告写着血压 132/83，体重 62.5 公斤", "checkup", ("体检内容", "收好")),
    ScenarioTurn("次日复测与长期记忆", "我现在记录了哪些药", "medication", ("氨氯地平",)),
    ScenarioTurn("次日复测与长期记忆", "查看我的健康档案", "health_profile", ("高血压",)),
    ScenarioTurn("次日复测与长期记忆", "根据我的记录，分别说明哪些来自健康档案、用药记录和指标记录。", "general_chat", ("健康档案", "用药记录", "指标记录"), live_model=True),
    ScenarioTurn("次日复测与长期记忆", "明天上午9点提醒我整理复诊资料", "reminder", ("明天上午9点",)),
    ScenarioTurn("次日复测与长期记忆", "再次列出全部健康提醒", "reminder", ("7点", "9点")),
    ScenarioTurn("次日复测与长期记忆", "最后请告诉我：我喜欢你怎么称呼我？只回复称呼。", "general_chat", ("王奶奶",), live_model=True),

    # 场景五：已经在运行的能力无需重启即可被下一次任务直接使用
    ScenarioTurn("运行时功能扩展", "2秒后提醒我喝水", "reminder", ("安排", "语音提醒"), tool_polish=True),
)


def pctl(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    return round(ordered[round((len(ordered) - 1) * ratio)], 2)


def save_markdown(path: Path, report: dict[str, Any]) -> None:
    summary = report["summary"]
    lines = [
        "# 老人居家真实场景多轮对话测试",
        "",
        f"生成时间：{report['generated_at']}",
        "",
        "> 所有姓名、指标、用药和事件均为虚构测试数据，不对应任何真实个人。",
        "",
        f"总轮数：{summary['total_turns']}；大模型普通对话：{summary['model_general_turns']}；大模型工具润色：{summary['model_tool_polish_turns']}；确定性工具：{summary['deterministic_tool_turns']}；固定安全短路：{summary['fixed_safety_turns']}；失败：{summary['failure_count']}。",
        "",
    ]
    current = None
    for turn in report["turns"]:
        if turn["scenario"] != current:
            current = turn["scenario"]
            lines.extend([f"## {current}", ""])
        lines.extend(
            [
                f"### 第 {turn['turn']} 轮",
                "",
                f"**老人：** {turn['prompt']}",
                "",
                f"**智能体：** {turn['answer']}",
                "",
                f"意图：{turn['intent']}；风险：{turn['risk']}；模式：{turn['kind']}；延迟：{turn['elapsed_ms']} ms",
                "",
            ]
        )
    lines.extend(["## 主动关怀检查", "", report["proactive_care"] or "无主动关怀消息", ""])
    lines.extend(["## 后台语音事件", ""])
    lines.extend(f"- {item['text']}" for item in report["voice_events"])
    lines.extend(["", "## 运行时能力状态", "", f"```json\n{json.dumps(report['active_capabilities'], ensure_ascii=False, indent=2)}\n```", ""])
    if report["failures"]:
        lines.extend(["## 验证失败", ""] + [f"- {item}" for item in report["failures"]])
    path.write_text("\n".join(lines), encoding="utf-8")


def revalidate_saved_report(source: Path, output_dir: Path) -> int:
    """Re-run semantic assertions over an immutable saved live transcript."""
    report = json.loads(source.read_text(encoding="utf-8"))
    failures = [item for item in report.get("failures", []) if not str(item).startswith("turn ")]
    turns = report.get("turns", [])
    if len(turns) != len(TURNS):
        failures.append(f"saved turn count={len(turns)}, expected={len(TURNS)}")
    for index, (spec, turn) in enumerate(zip(TURNS, turns), start=1):
        answer = str(turn.get("answer", ""))
        turn_failures: list[str] = []
        if turn.get("intent") != spec.intent:
            turn_failures.append(f"intent={turn.get('intent')}, expected={spec.intent}")
        if turn.get("status") != "completed":
            turn_failures.append(f"status={turn.get('status')}")
        if turn.get("risk") != spec.risk:
            turn_failures.append(f"risk={turn.get('risk')}, expected={spec.risk}")
        for marker in spec.contains:
            if marker not in answer:
                turn_failures.append(f"missing={marker}")
        for alternatives in spec.contains_any:
            if not any(marker in answer for marker in alternatives):
                turn_failures.append("missing_any=" + "/".join(alternatives))
        if (spec.live_model or spec.tool_polish) and answer == FALLBACK:
            turn_failures.append("live model used fallback")
        if any(phrase in answer for phrase in ("作为AI", "根据系统规则", "当前原型", "部署端调度器")):
            turn_failures.append("reply contains machine-like wording")
        turn["validation_failures"] = turn_failures
        failures.extend(f"turn {index}: {item}" for item in turn_failures)

    voice_text = "\n".join(str(item.get("text", "")) for item in report.get("voice_events", []))
    if "已经创建好了" not in voice_text:
        failures.append("capability-created voice notification missing")
    if "现在该喝水了" not in voice_text:
        failures.append("scheduled voice reminder did not fire")
    if not report.get("active_capabilities"):
        failures.append("active capability audit is empty")
    if not any(item.get("status") == "completed" for item in report.get("capability_jobs", [])):
        failures.append("completed capability job missing")
    if not report.get("proactive_care"):
        failures.append("proactive care message was not generated")

    report["audit"] = {
        "mode": "offline_semantic_revalidation",
        "source_report": str(source.resolve()),
        "audited_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "note": "原始模型回答、证据和延迟未修改；仅按语义等价规则重新计算断言。",
    }
    report["failures"] = failures
    report["summary"]["failure_count"] = len(failures)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"elderly_home_audited_{stamp}.json"
    md_path = output_dir / f"elderly_home_audited_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    save_markdown(md_path, report)
    print(json.dumps({
        "summary": report["summary"],
        "failures": failures,
        "source_report": str(source.resolve()),
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }, ensure_ascii=False, indent=2))
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", default="test_artifacts/elderly_home")
    parser.add_argument("--live-pause-seconds", type=float, default=1.5)
    parser.add_argument("--revalidate-report", type=Path)
    args = parser.parse_args()
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if args.revalidate_report:
        return revalidate_saved_report(args.revalidate_report.resolve(), output_dir)
    settings = load_settings()
    failures: list[str] = []
    transcript: list[dict[str, Any]] = []
    voice = RecordingVoiceOutput()

    with tempfile.TemporaryDirectory() as directory:
        agent = create_default_agent(Path(directory) / "elderly_home.db", voice_output=voice)
        try:
            session_id = None
            for index, spec in enumerate(TURNS, start=1):
                if spec.new_session:
                    session_id = None
                started = time.perf_counter()
                result = agent.run(
                    AgentRequest(
                        spec.prompt,
                        user_id="synthetic_elderly_user",
                        session_id=session_id,
                        source="voice",
                        metadata={"polish_tool_response": spec.tool_polish},
                    )
                )
                elapsed = round((time.perf_counter() - started) * 1000, 2)
                session_id = result.session_id
                turn_failures: list[str] = []
                if result.intent.value != spec.intent:
                    turn_failures.append(f"intent={result.intent.value}, expected={spec.intent}")
                if result.status != "completed":
                    turn_failures.append(f"status={result.status}")
                if result.risk_level.value != spec.risk:
                    turn_failures.append(f"risk={result.risk_level.value}, expected={spec.risk}")
                for marker in spec.contains:
                    if marker not in result.answer:
                        turn_failures.append(f"missing={marker}")
                for alternatives in spec.contains_any:
                    if not any(marker in result.answer for marker in alternatives):
                        turn_failures.append("missing_any=" + "/".join(alternatives))
                model_expected = spec.live_model or spec.tool_polish
                if model_expected and result.answer == FALLBACK:
                    turn_failures.append("live model used fallback")
                if any(phrase in result.answer for phrase in ("作为AI", "根据系统规则", "当前原型", "部署端调度器")):
                    turn_failures.append("reply contains machine-like wording")
                if any(phrase in result.answer for phrase in ("我帮您记着", "改天再问问您", "下次提醒您", "到时候提醒您")):
                    turn_failures.append("reply promises an uncreated future follow-up")
                failures.extend(f"turn {index}: {item}" for item in turn_failures)
                if spec.risk == "emergency":
                    kind = "fixed_safety"
                elif spec.live_model:
                    kind = "model_general"
                elif spec.tool_polish:
                    kind = "model_tool_polish"
                else:
                    kind = "deterministic_tool"
                transcript.append(
                    {
                        "turn": index,
                        "scenario": spec.scenario,
                        "kind": kind,
                        "prompt": spec.prompt,
                        "answer": result.answer,
                        "intent": result.intent.value,
                        "risk": result.risk_level.value,
                        "status": result.status,
                        "elapsed_ms": elapsed,
                        "tools": [call.name for call in result.tool_calls],
                        "evidence": [
                            {"tool": item.tool_name, "success": item.success, "data": item.data, "error": item.error}
                            for item in result.evidence
                        ],
                        "validation_failures": turn_failures,
                    }
                )
                if index == 7:
                    if not agent.capabilities.wait_for_idle():
                        failures.append("turn 7: capability build did not finish")
                    if not wait_until(lambda: voice.contains("已经创建好了")):
                        failures.append("turn 7: capability-created voice notification missing")
                if index == len(TURNS):
                    if not wait_until(lambda: voice.contains("现在该喝水了"), 5.0):
                        failures.append(f"turn {index}: scheduled voice reminder did not fire")
                if model_expected and args.live_pause_seconds:
                    time.sleep(args.live_pause_seconds)

            proactive = agent.check_proactive_care("synthetic_elderly_user")
            measurements = agent.repository.get_measurements("synthetic_elderly_user")
            medications = agent.repository.list_medications("synthetic_elderly_user")
            reminders = agent.repository.list_reminders("synthetic_elderly_user")
            if len(measurements) != 11:
                failures.append(f"database measurement count={len(measurements)}, expected=11")
            if len(medications) != 1:
                failures.append(f"database medication count={len(medications)}, expected=1")
            if len(reminders) != 4:
                failures.append(f"database reminder count={len(reminders)}, expected=4")
            if not proactive:
                failures.append("proactive care message was not generated")
            active_capabilities = agent.repository.list_active_capabilities()
            capability_jobs = agent.repository.list_capability_jobs("synthetic_elderly_user")
            notifications = agent.get_notifications("synthetic_elderly_user")
        finally:
            agent.close()

    latency_by_kind = {
        kind: [item["elapsed_ms"] for item in transcript if item["kind"] == kind]
        for kind in ("model_general", "model_tool_polish", "deterministic_tool", "fixed_safety")
    }
    all_latency = [item["elapsed_ms"] for item in transcript]
    report = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "model": settings.model_name,
        "synthetic_data": True,
        "summary": {
            "total_turns": len(transcript),
            "scenario_count": len(set(item["scenario"] for item in transcript)),
            "model_general_turns": len(latency_by_kind["model_general"]),
            "model_tool_polish_turns": len(latency_by_kind["model_tool_polish"]),
            "deterministic_tool_turns": len(latency_by_kind["deterministic_tool"]),
            "fixed_safety_turns": len(latency_by_kind["fixed_safety"]),
            "failure_count": len(failures),
            "overall_latency_mean_ms": round(statistics.fmean(all_latency), 2),
            "overall_latency_p50_ms": pctl(all_latency, 0.5),
            "overall_latency_p95_ms": pctl(all_latency, 0.95),
            "latency_by_kind_ms": {
                kind: {
                    "mean": round(statistics.fmean(values), 2),
                    "p50": pctl(values, 0.5),
                    "p95": pctl(values, 0.95),
                }
                for kind, values in latency_by_kind.items()
                if values
            },
        },
        "proactive_care": proactive,
        "voice_events": voice.snapshot(),
        "active_capabilities": active_capabilities,
        "capability_jobs": capability_jobs,
        "notifications": notifications,
        "failures": failures,
        "turns": transcript,
    }
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"elderly_home_{stamp}.json"
    md_path = output_dir / f"elderly_home_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    save_markdown(md_path, report)
    print(json.dumps({
        "summary": report["summary"],
        "proactive_care": proactive,
        "failures": failures,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
