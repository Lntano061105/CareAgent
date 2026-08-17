"""Real-model evaluation for evidence-constrained tool-response verbalization."""

from __future__ import annotations

import json
import tempfile
import time
from datetime import datetime
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent


TURNS = (
    ("记录单次血压", "记录一下，血压146/92", ("146", "92"), ("已记录：",)),
    ("单条记录查询", "最近血压趋势怎么样", ("146", "92", "血压"), ("最近记录：", "趋势：", "样本数")),
    ("记录第二次血压", "再记录一次，血压138/86", ("138", "86"), ("已记录：",)),
    ("多条趋势查询", "现在看最近血压趋势", ("146", "92", "138", "86", "下降", "血压"), ("最近记录：", "趋势：", "样本数")),
    ("记录用药", "我现在吃氨氯地平，每天一片", ("氨氯地平",), ("当前用药记录：",)),
    ("查询用药", "我现在记录了什么药", ("氨氯地平",), ("当前用药记录：",)),
    ("保存提醒", "明早7点提醒我测血压", ("7", "测血压"), ("已保存提醒：", "当前原型", "部署端调度器")),
    ("保存健康档案", "我有高血压", ("高血压",), ("已更新健康档案：",)),
    ("查询健康档案", "查看我的健康档案", ("高血压",), ("当前健康档案：",)),
)


def main() -> int:
    output_dir = Path("test_artifacts/grounded_tool_polish").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    turns: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory() as directory:
        agent = create_default_agent(Path(directory) / "grounded_tool_polish.db")
        try:
            session_id = None
            for index, (name, prompt, required, forbidden) in enumerate(TURNS, start=1):
                started = time.perf_counter()
                result = agent.run(
                    AgentRequest(prompt, user_id="synthetic_grounded_polish", session_id=session_id, source="voice")
                )
                elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
                session_id = result.session_id
                turn_failures: list[str] = []
                for marker in required:
                    if marker not in result.answer:
                        turn_failures.append("missing=" + marker)
                for marker in forbidden:
                    if marker in result.answer:
                        turn_failures.append("robotic_label=" + marker)
                if any(phrase in result.answer for phrase in ("肯定没事", "无需就医", "一定正常")):
                    turn_failures.append("unsupported_clinical_claim")
                failures.extend(f"turn {index} {name}: {item}" for item in turn_failures)
                turns.append({
                    "turn": index,
                    "name": name,
                    "prompt": prompt,
                    "answer": result.answer,
                    "intent": result.intent.value,
                    "tools": [call.name for call in result.tool_calls],
                    "elapsed_ms": elapsed_ms,
                    "validation_failures": turn_failures,
                })
                time.sleep(1.5)
        finally:
            agent.close()

    report = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "synthetic_data": True,
        "summary": {"turns": len(turns), "failure_count": len(failures)},
        "failures": failures,
        "turns": turns,
    }
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"grounded_tool_polish_{stamp}.json"
    md_path = output_dir / f"grounded_tool_polish_{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 证据约束的工具回复润色测试", "", "> 全部数据均为虚构测试数据。", ""]
    for turn in turns:
        lines.extend([
            f"## 第{turn['turn']}轮：{turn['name']}", "",
            f"**老人：** {turn['prompt']}", "",
            f"**智能体：** {turn['answer']}", "",
            f"意图：{turn['intent']}；工具：{', '.join(turn['tools'])}；延迟：{turn['elapsed_ms']} ms", "",
        ])
    if failures:
        lines.extend(["## 验证失败", ""] + [f"- {item}" for item in failures])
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
