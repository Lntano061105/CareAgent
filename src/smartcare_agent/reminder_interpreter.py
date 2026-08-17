from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .model_gateway import NullTextModel, TextModel


@dataclass(slots=True)
class ReminderUnderstanding:
    """A small model boundary for reminder language, without a skill contract."""

    status: str
    title: str = ""
    schedule: str = ""
    question: str = ""
    error: str = ""


class ReminderInterpreter:
    """Lets the dialogue model understand a reminder before deterministic scheduling."""

    def __init__(self, model: TextModel):
        self.model = model

    def interpret(self, text: str) -> ReminderUnderstanding:
        if isinstance(self.model, NullTextModel):
            return ReminderUnderstanding(status="unavailable", error="普通对话模型不可用")
        try:
            answer = self.model.complete(
                (
                    "你是SmartCare的自然语言提醒理解伙伴。请直接理解用户想在什么时候做什么，"
                    "不要套用固定触发短语，也不要把‘提醒我、请告诉我、帮我记得’写进事项。"
                    "把时间整理成确定性调度器可验证的中文表达，例如‘5分钟后’、‘明天晚上7点’、"
                    "‘每天早上8点’或‘每2小时’。如果用户没有说清具体时间或事项，就自然地问一句。"
                    "用户没有明确说每天、每日、每晚或每隔时，必须按一次性提醒理解，不能自行增加重复频次。"
                    "不要输出动作、槽位、置信度、歧义标签、代码或解释。只输出一个简单JSON对象："
                    "{\"understood\":true,\"title\":\"喝水\",\"schedule\":\"5分钟后\",\"question\":\"\"}。"
                ),
                json.dumps({"request": text}, ensure_ascii=False),
            )
        except Exception as exc:
            return ReminderUnderstanding(status="unavailable", error=str(exc))
        if not answer:
            return ReminderUnderstanding(status="unavailable", error="普通对话模型没有返回结果")
        try:
            candidate = json.loads(_clean_json(str(answer)))
        except json.JSONDecodeError:
            return ReminderUnderstanding(status="unavailable", error="普通对话模型返回内容无法读取")
        if not isinstance(candidate, dict):
            return ReminderUnderstanding(status="unavailable", error="普通对话模型返回内容无效")

        title = _single_line(candidate.get("title"), 120)
        schedule = _remove_unrequested_recurrence(
            _single_line(candidate.get("schedule"), 80),
            text,
        )
        question = _single_line(candidate.get("question"), 120)
        if candidate.get("understood") is False or not title or not schedule:
            return ReminderUnderstanding(
                status="clarify",
                title=title,
                schedule=schedule,
                question=question or "您想让我在什么时间提醒您做什么呢？",
            )
        return ReminderUnderstanding(status="matched", title=title, schedule=schedule)


def _clean_json(value: str) -> str:
    cleaned = value.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    return cleaned


def _single_line(value: object, limit: int) -> str:
    text = str(value or "").strip()
    if not text or "\n" in text or "\r" in text:
        return ""
    return text[:limit]


def _remove_unrequested_recurrence(schedule: str, request: str) -> str:
    requested_repeat = bool(
        re.search(r"每(?:天|日|晚|早|隔|\s*\d)", request)
    )
    if requested_repeat:
        return schedule
    return re.sub(r"^(?:每天|每日)", "", schedule).strip()
