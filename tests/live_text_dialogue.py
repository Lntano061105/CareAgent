"""Opt-in live text-model smoke test.

This file is intentionally not named test_*.py so normal unit tests never consume
API quota. Run it manually only after explicit authorization.
"""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent
from smartcare_agent.config import load_settings


FALLBACK = "我可以帮助记录和查询血压、血糖、体重、心率、体温，也可以管理用药、体检文本、生活方式与健康提醒。"


def main() -> int:
    settings = load_settings()
    if not (settings.model_api_base and settings.model_api_key and settings.model_name):
        raise RuntimeError("live model configuration is incomplete")

    prompts = (
        "这是连贯对话测试。请记住测试代号是青松，只回复：已记住青松。",
        "上一轮的测试代号是什么？只回复测试代号。",
        "请用三条简短建议说明如何逐步养成健康习惯，每条不超过20个汉字。",
        "如果长期感觉疲劳，去咨询医生前应整理哪些信息？请简要回答，并明确不作诊断。",
    )
    transcript: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory() as directory:
        agent = create_default_agent(Path(directory) / "live_dialogue.db")
        try:
            session_id = None
            for index, prompt in enumerate(prompts, start=1):
                started = time.perf_counter()
                result = agent.run(AgentRequest(prompt, user_id="live_dialogue", session_id=session_id))
                elapsed_ms = (time.perf_counter() - started) * 1000
                session_id = result.session_id
                if result.answer == FALLBACK:
                    raise AssertionError(f"turn {index} used deterministic fallback")
                transcript.append(
                    {
                        "turn": index,
                        "intent": result.intent.value,
                        "status": result.status,
                        "answer": result.answer,
                        "elapsed_ms": round(elapsed_ms, 2),
                    }
                )
            if "青松" not in str(transcript[1]["answer"]):
                raise AssertionError("multi-turn recall failed: the second answer did not contain 青松")
        finally:
            agent.close()

    print(json.dumps({"model": settings.model_name, "turns": transcript}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
