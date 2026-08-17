from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from smartcare_agent import AgentRequest, create_default_agent


@dataclass
class CountingModel:
    delegate: Any
    calls: int = 0
    responses: list[str] = field(default_factory=list)

    def complete(self, *args: Any, **kwargs: Any) -> str:
        self.calls += 1
        response = self.delegate.complete(*args, **kwargs)
        self.responses.append(str(response or ""))
        return response


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a redacted live blood-pressure guidance dialogue"
    )
    parser.add_argument("--db", default="data/blood_pressure_guidance_live.db")
    parser.add_argument("--user", default="blood_pressure_guidance_live_demo")
    return parser


def serialize_result(request_text: str, result: Any) -> dict[str, Any]:
    return {
        "request": request_text,
        "answer": result.answer,
        "intent": result.intent.value,
        "risk_level": result.risk_level.value,
        "status": result.status,
        "latency_ms": round(result.latency_ms, 2),
        "tool_calls": [
            {"name": item.name, "arguments": item.arguments}
            for item in result.tool_calls
        ],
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


def main() -> int:
    args = build_parser().parse_args()
    agent = create_default_agent(Path(args.db))
    counter = CountingModel(agent.responder.model)
    agent.responder.model = counter
    try:
        record_text = "血压146/92，帮我记一下"
        recorded = agent.run(
            AgentRequest(
                record_text,
                user_id=args.user,
                metadata={"polish_tool_response": False},
            )
        )
        advice_text = "我最近血压有一点高，应该怎么调整？"
        advised = agent.run(
            AgentRequest(
                advice_text,
                user_id=args.user,
                session_id=recorded.session_id,
            )
        )
        raw_response = counter.responses[-1].strip() if counter.responses else ""
        payload = {
            "scenario": "blood_pressure_record_then_guidance",
            "synthetic_health_data_only": True,
            "secrets_redacted": True,
            "conversation_model": {
                "configured": bool(
                    agent.settings.model_api_base
                    and agent.settings.model_api_key
                    and agent.settings.model_name
                ),
                "name": agent.settings.model_name or "local_fallback",
                "calls": counter.calls,
                "thinking_mode": "disabled",
                "polish_accepted": bool(raw_response and advised.answer == raw_response),
            },
            "skill_model": {
                "configured": bool(
                    agent.settings.skill_model_api_base
                    and agent.settings.skill_model_api_key
                    and agent.settings.skill_model_name
                ),
                "name": agent.settings.skill_model_name or "conversation_model_fallback",
                "calls": 0,
                "reason": "registered health tools handled the request; no skill synthesis job was created",
            },
            "turns": [
                serialize_result(record_text, recorded),
                serialize_result(advice_text, advised),
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        required_groups = (
            ("146",),
            ("92",),
            ("复测", "再测"),
            ("少盐", "过咸", "腌制"),
            ("不要自行", "不能自行", "不可自行"),
            ("反复偏高", "持续偏高"),
            ("医生", "专业人员"),
            ("胸痛伴呼吸困难",),
            ("急救",),
        )
        expected_tools = {
            "query_metric_history",
            "analyze_metric_trend",
            "generate_lifestyle_advice",
        }
        succeeded = (
            recorded.status == "completed"
            and advised.status == "completed"
            and expected_tools.issubset({item.name for item in advised.tool_calls})
            and all(
                any(fragment in advised.answer for fragment in group)
                for group in required_groups
            )
            and counter.calls == 1
        )
        return 0 if succeeded else 1
    finally:
        agent.close()


if __name__ == "__main__":
    raise SystemExit(main())
