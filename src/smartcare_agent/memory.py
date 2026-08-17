from __future__ import annotations

import time
import re
from dataclasses import dataclass
from typing import Any

from .models import AgentRequest, AgentResult
from .storage import HealthRepository


@dataclass(slots=True)
class AgentContext:
    profile: dict[str, dict[str, Any]]
    recent_facts: list[dict[str, Any]]
    recent_measurements: list[dict[str, Any]]
    medications: list[dict[str, Any]]
    messages: list[dict[str, Any]]

    def as_prompt_block(self) -> str:
        sections: list[str] = []
        if self.profile:
            sections.append(f"用户健康档案：{self.profile}")
        if self.medications:
            names = "、".join(item["name"] for item in self.medications)
            sections.append(f"当前记录用药：{names}")
        if self.recent_measurements:
            values = [
                time.strftime("%Y-%m-%d %H:%M", time.localtime(float(item["measured_at"])))
                + f" {item['metric_type']}={item['primary_value']}"
                + (f"/{item['secondary_value']}" if item.get("secondary_value") is not None else "")
                + f" {item['unit']}"
                for item in self.recent_measurements[:5]
            ]
            sections.append("最近指标（由新到旧排列）：" + "；".join(values))
        if self.recent_facts:
            sections.append("相关长期事实：" + "；".join(item["content"] for item in self.recent_facts[:5]))
        if self.messages:
            role_labels = {"user": "用户", "assistant": "助手", "system": "系统"}
            dialogue = [
                f"{role_labels.get(item['role'], item['role'])}：{item['content']}"
                for item in self.messages[-8:]
            ]
            sections.append("最近对话：\n" + "\n".join(dialogue))
        return "\n".join(sections)


class MemoryManager:
    def __init__(self, repository: HealthRepository, history_limit: int = 12):
        self.repository = repository
        self.history_limit = history_limit

    def build_context(self, request: AgentRequest) -> AgentContext:
        return AgentContext(
            profile=self.repository.get_profile(request.user_id),
            recent_facts=self.repository.get_recent_facts(request.user_id, limit=8),
            recent_measurements=self.repository.get_measurements(request.user_id, limit=10),
            medications=self.repository.list_medications(request.user_id),
            messages=self.repository.get_messages(request.session_id or "", limit=self.history_limit)
            if request.session_id
            else [],
        )

    def begin_turn(self, request: AgentRequest) -> None:
        """Persist the user's words at receipt time, before any long model work starts."""
        if not request.session_id:
            raise ValueError("request.session_id is required before beginning a turn")
        self.repository.append_message(
            request.session_id,
            "user",
            request.text,
            created_at=request.timestamp,
        )

    def commit(self, request: AgentRequest, result: AgentResult) -> None:
        if not result.session_id:
            raise ValueError("result.session_id is required before committing memory")
        self.repository.append_message(result.session_id, "assistant", result.answer)

        # Store a small set of durable, user-stated preferences without asking a model
        # to invent facts. Structured metric and medication updates are handled by tools.
        preference_markers = ("我喜欢", "我习惯", "我不喜欢", "我每天", "我通常")
        if any(marker in request.text for marker in preference_markers):
            fact = self._extract_durable_fact(request.text)
            self.repository.add_fact(
                request.user_id,
                category="preference",
                content=fact,
                session_id=result.session_id,
            )

    @staticmethod
    def _extract_durable_fact(text: str) -> str:
        """Keep the preference while dropping conversational instructions."""
        name = re.search(r"我喜欢(?:你|别人)?叫我([\u4e00-\u9fa5A-Za-z0-9_-]{1,12})", text)
        if name:
            return "用户偏好称呼：" + name.group(1)
        patterns = (
            (r"我通常([^，。；!?！？]{1,60})", "用户通常"),
            (r"我每天([^，。；!?！？]{1,60})", "用户每天"),
            (r"我习惯([^，。；!?！？]{1,60})", "用户习惯"),
            (r"我不喜欢([^，。；!?！？]{1,60})", "用户不喜欢"),
            (r"我喜欢([^，。；!?！？]{1,60})", "用户喜欢"),
        )
        for pattern, prefix in patterns:
            match = re.search(pattern, text)
            if match:
                return prefix + match.group(1).strip()
        first_clause = re.split(r"[，。；!?！？]", text, maxsplit=1)[0].strip()
        return first_clause[:100]
