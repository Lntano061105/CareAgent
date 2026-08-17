from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .metrics import MetricPipeline, metric_type_from_text
from .models import AgentRequest, Intent, Plan, ToolCall
from .reminder_interpreter import ReminderInterpreter
from .scheduling import ScheduleValidationError
from .scheduling import parse_schedule
from .storage import HealthRepository
from .tools import ToolRegistry, extract_medication_arguments


class IntentClassifier:
    """Auditable, deterministic classifier for the MVP's bounded intents."""

    def __init__(self, metric_pipeline: MetricPipeline):
        self.metric_pipeline = metric_pipeline

    def classify(self, text: str) -> Intent:
        if any(word in text for word in ("紧急", "危险", "风险筛查", "评估风险")):
            return Intent.RISK_SCREENING
        contextual_synthesis = (
            "基于已经保存的信息",
            "基于已有信息",
            "基于我的记录",
            "根据我的记录",
            "结合已有信息",
            "列出我已经保存",
        )
        if any(phrase in text for phrase in contextual_synthesis):
            return Intent.GENERAL_CHAT
        if any(word in text for word in ("提醒", "闹钟", "定时")):
            return Intent.REMINDER
        if any(word in text for word in ("体检", "检查报告", "检验报告")):
            return Intent.CHECKUP
        if any(word in text for word in (
            "药", "服用", "吃的药", "用药", "现在吃", "正在吃", "一起吃", "合用", "冲突", "相互作用"
        )):
            return Intent.MEDICATION
        if any(word in text for word in ("饮食", "运动", "睡眠", "锻炼", "生活方式")):
            return Intent.LIFESTYLE
        if any(word in text for word in ("档案", "病史", "过敏史", "慢性病")) or re.search(
            r"(?:我有|患有|诊断为)(?:高血压|糖尿病|冠心病|高脂血症|哮喘|慢性阻塞性肺疾病)|(?:我)?对.{1,20}?(?:过敏|有过敏反应)",
            text,
        ):
            return Intent.HEALTH_PROFILE
        metric = metric_type_from_text(text)
        if metric:
            extracted = self.metric_pipeline.extract(text)
            query_words = ("历史", "趋势", "变化", "最近", "多少次", "怎么样", "正常吗", "分析")
            if any(word in text for word in query_words) and not extracted.measurements:
                return Intent.QUERY_METRIC
            if extracted.measurements or any(word in text for word in ("记录", "保存", "登记")):
                return Intent.RECORD_METRIC
            return Intent.QUERY_METRIC
        return Intent.GENERAL_CHAT


@dataclass(slots=True)
class RuleBasedPlanner:
    repository: HealthRepository
    registry: ToolRegistry
    reminder_interpreter: ReminderInterpreter | None = None

    def plan(self, request: AgentRequest, intent: Intent) -> Plan:
        if intent == Intent.REMINDER and not self._is_reminder_list_request(request.text):
            semantic_plan = self._semantic_reminder_plan(request)
            if semantic_plan is not None:
                return semantic_plan
        calls = self._base_calls(request, intent)
        calls = self._apply_evolved_sequence(intent, calls)
        return Plan(intent=intent, steps=calls, direct_response=not calls)

    def _semantic_reminder_plan(self, request: AgentRequest) -> Plan | None:
        if self.reminder_interpreter is None:
            return None
        interpretation = self.reminder_interpreter.interpret(request.text)
        if interpretation.status in {"unavailable", "no_match"}:
            return None
        if interpretation.status == "clarify":
            return Plan(
                intent=Intent.REMINDER,
                direct_response=True,
                direct_answer=interpretation.question,
            )
        if interpretation.status != "matched":
            return Plan(
                intent=Intent.REMINDER,
                direct_response=True,
                direct_answer=(
                    "我听出了您想设提醒，但事项和时间还没有完全分清。"
                    "您可以再说一遍，例如‘晚上7点提醒我下楼散步’。"
                ),
            )
        try:
            parse_schedule(interpretation.schedule, request.timestamp)
        except ScheduleValidationError as exc:
            message = str(exc)
            if "已经过去" in message:
                answer = "这个时间今天已经过去了。您想改到明天同一时间，还是另定一个时间？"
            else:
                answer = "这个提醒的时间我还不能安全确定。您可以再说得具体一点，我再帮您安排。"
            return Plan(intent=Intent.REMINDER, direct_response=True, direct_answer=answer)
        call = ToolCall("set_health_reminder", {
            "title": interpretation.title,
            "schedule": interpretation.schedule,
            "note": request.text,
            "interpretation_source": "dialogue_model_reminder_understanding",
        })
        return Plan(intent=Intent.REMINDER, steps=[call], direct_response=False)

    def _base_calls(self, request: AgentRequest, intent: Intent) -> list[ToolCall]:
        text = request.text
        metric_type = metric_type_from_text(text)
        if intent == Intent.RECORD_METRIC:
            calls = [ToolCall("record_health_metrics", {"text": text})]
            if metric_type == "blood_pressure" and self._asks_for_metric_guidance(text):
                calls.append(ToolCall("generate_lifestyle_advice", {"focus": "blood_pressure"}))
            return calls
        if intent == Intent.QUERY_METRIC:
            if not metric_type:
                return []
            calls = [ToolCall("query_metric_history", {"metric_type": metric_type, "limit": 10})]
            if any(word in text for word in ("趋势", "变化", "最近")):
                calls.append(ToolCall("analyze_metric_trend", {"metric_type": metric_type}))
            if any(word in text for word in ("正常吗", "怎么样", "分析", "解读")) and not any(
                word in text for word in ("趋势", "变化")
            ):
                calls.append(ToolCall("interpret_health_indicator", {"metric_type": metric_type}))
            if metric_type == "blood_pressure" and self._asks_for_metric_guidance(text):
                calls.append(ToolCall("generate_lifestyle_advice", {"focus": "blood_pressure"}))
            return calls
        if intent == Intent.MEDICATION:
            if any(word in text for word in ("记不清", "不记得", "忘了", "漏服", "再吃一片", "重复服")):
                return [ToolCall("list_medications"), ToolCall("medication_uncertainty_guidance")]
            if any(word in text for word in ("哪些药", "什么药", "用药记录", "药物清单")):
                return [ToolCall("list_medications")]
            if any(word in text for word in ("相互作用", "一起吃", "冲突")):
                return [
                    ToolCall("list_medications"),
                    ToolCall("check_drug_interaction", {"new_drug": self._extract_interaction_drug(text)}),
                ]
            args = extract_medication_arguments(text)
            return [ToolCall("record_medication", args)] if args.get("name") else [ToolCall("list_medications")]
        if intent == Intent.CHECKUP:
            return [ToolCall("parse_checkup_text", {"report_text": text})]
        if intent == Intent.LIFESTYLE:
            focus = "diet" if "饮食" in text else "exercise" if any(w in text for w in ("运动", "锻炼")) else "sleep" if "睡眠" in text else "overall"
            if any(word in text for word in ("记录", "昨天", "今天", "昨晚")):
                return [ToolCall("record_lifestyle", {"category": focus, "value": text})]
            return [ToolCall("generate_lifestyle_advice", {"focus": focus})]
        if intent == Intent.REMINDER:
            if self._is_reminder_list_request(text):
                return [ToolCall("list_health_reminders")]
            schedule = self._extract_schedule(text)
            title = self._extract_reminder_title(text)
            return [ToolCall("set_health_reminder", {
                "title": title,
                "schedule": schedule,
                "note": text,
                "interpretation_source": "rule_fallback",
            })]
        if intent == Intent.RISK_SCREENING:
            return [ToolCall("basic_health_risk_screening")]
        if intent == Intent.HEALTH_PROFILE:
            update = self._extract_profile_update(text)
            return [ToolCall("update_health_profile", update)] if update else [ToolCall("load_health_profile")]
        if intent == Intent.PROACTIVE_CARE:
            return [ToolCall("basic_health_risk_screening")]
        return []

    @staticmethod
    def _asks_for_metric_guidance(text: str) -> bool:
        return any(phrase in text for phrase in (
            "怎么办", "怎么调", "如何调", "怎么改善", "如何改善", "怎么控制", "如何控制",
            "给点建议", "给些建议", "有什么建议", "注意什么", "需要注意", "偏高", "有点高", "有一点高", "太高",
        ))

    @staticmethod
    def _is_reminder_list_request(text: str) -> bool:
        return any(word in text for word in (
            "有哪些", "列出", "查看", "提醒记录", "都告诉我", "现在的提醒", "全部提醒"
        ))

    def _apply_evolved_sequence(self, intent: Intent, calls: list[ToolCall]) -> list[ToolCall]:
        if len(calls) < 2:
            return calls
        strategy = self.repository.get_active_strategy(f"tool_sequence:{intent.value}")
        if not strategy:
            return calls
        allowed = {call.name: call for call in calls}
        sequence = strategy.get("content", {}).get("tools", [])
        evolved = [allowed[name] for name in sequence if name in allowed]
        evolved.extend(call for call in calls if call.name not in sequence)
        return evolved

    @staticmethod
    def _extract_schedule(text: str) -> str:
        normalized = RuleBasedPlanner._normalize_time_expressions(text)
        relative = re.search(r"(\d+\s*(?:秒|分钟|小时)后|每(?:隔)?\d+\s*(?:分钟|小时))", normalized)
        if relative:
            return relative.group(1).replace(" ", "")
        match = re.search(r"((?:每天|每日|每周\S*|明天|今天)?\s*(?:上午|下午|晚上|早上|中午)?\s*\d{1,2}(?::\d{1,2}|点(?:钟|半|\d{1,2}分)?)?)", normalized)
        return match.group(1).strip().replace("点钟", "点") if match else ""

    @staticmethod
    def _extract_reminder_title(text: str) -> str:
        cleaned = RuleBasedPlanner._normalize_time_expressions(text)
        cleaned = re.sub(r"(?:请|帮我|设置|设个|建立|添加|提醒我|提醒)", "", cleaned)
        cleaned = re.sub(r"\d+\s*(?:秒|分钟|小时)后|每(?:隔)?\d+\s*(?:分钟|小时)", "", cleaned)
        cleaned = re.sub(r"(?:每天|每日|每周\S*|明天|今天)?\s*(?:上午|下午|晚上|早上|中午)?\s*\d{1,2}(?::\d{1,2}|点(?:钟|半|\d{1,2}分)?)?", "", cleaned)
        return cleaned.strip(" ，。")[:40] or "健康提醒"

    @staticmethod
    def _normalize_time_expressions(text: str) -> str:
        replacements = {
            "今晚": "今天晚上",
            "今早": "今天早上",
            "明早": "明天早上",
            "明晚": "明天晚上",
        }
        normalized = text
        for source, target in replacements.items():
            normalized = normalized.replace(source, target)
        return normalized

    @staticmethod
    def _extract_profile_update(text: str) -> dict[str, Any] | None:
        allergy = re.search(r"(?:我)?对(.{1,20}?)(?:过敏|有过敏反应)", text)
        if allergy:
            return {"category": "allergy", "key": allergy.group(1).strip(), "value": True}
        condition = re.search(r"(?:我有|患有|诊断为)(高血压|糖尿病|冠心病|高脂血症|哮喘|慢性阻塞性肺疾病)", text)
        if condition:
            return {"category": "condition", "key": condition.group(1), "value": True}
        return None

    @staticmethod
    def _extract_interaction_drug(text: str) -> str:
        match = re.search(
            r"([\u4e00-\u9fa5A-Za-z0-9-]{2,20})和([\u4e00-\u9fa5A-Za-z0-9-]{2,20}?)(?:一起吃|合用|有冲突|相互作用)",
            text,
        )
        return match.group(2) if match else ""
