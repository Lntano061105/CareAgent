from __future__ import annotations

import argparse
import json

from .agent import create_default_agent
from .models import AgentRequest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SmartCare health-management agent")
    parser.add_argument("--db", default="data/smartcare.db", help="SQLite database path")
    parser.add_argument("--user", default="default", help="user id")
    parser.add_argument("--once", help="process one text request and exit")
    parser.add_argument("--care", action="store_true", help="run one proactive-care check")
    parser.add_argument("--json", action="store_true", help="print machine-readable result")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    agent = create_default_agent(args.db)
    try:
        if args.care:
            print(agent.check_proactive_care(args.user) or "当前没有新的主动关怀消息。")
            return 0
        if args.once:
            return _print_result(agent.run(AgentRequest(args.once, user_id=args.user)), args.json)
        session_id: str | None = None
        print("SmartCare Agent 已启动。输入 exit 退出。")
        while True:
            try:
                text = input("你> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if text.lower() in {"exit", "quit", "退出"}:
                break
            if not text:
                continue
            result = agent.run(AgentRequest(text, user_id=args.user, session_id=session_id))
            session_id = result.session_id
            _print_result(result, args.json)
        return 0
    finally:
        agent.close()


def _print_result(result, as_json: bool) -> int:
    if as_json:
        print(json.dumps({
            "answer": result.answer,
            "intent": result.intent.value,
            "risk_level": result.risk_level.value,
            "status": result.status,
            "session_id": result.session_id,
            "latency_ms": round(result.latency_ms, 2),
        }, ensure_ascii=False))
    else:
        print("助手> " + result.answer)
    return 0 if result.status == "completed" else 1
