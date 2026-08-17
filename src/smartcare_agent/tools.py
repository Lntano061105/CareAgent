from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from .metrics import METRIC_LABELS, MetricPipeline, measurement_summary, metric_type_from_text
from .models import AgentRequest, ToolCall, ToolResult
from .storage import HealthRepository
from .weather import OpenMeteoWeatherService, WeatherService


@dataclass(slots=True)
class ToolContext:
    request: AgentRequest
    repository: HealthRepository
    metric_pipeline: MetricPipeline


ToolHandler = Callable[[dict[str, Any], ToolContext], dict[str, Any]]


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    handler: ToolHandler
    category: str
    permission: str = "health:read"
    input_fields: tuple[str, ...] = ()
    output_fields: tuple[str, ...] = ()
    discovery_terms: tuple[str, ...] = ()


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"duplicate tool: {spec.name}")
        self._tools[spec.name] = spec

    def names(self) -> list[str]:
        return sorted(self._tools)

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "category": spec.category,
                "permission": spec.permission,
                "input_fields": list(spec.input_fields),
                "output_fields": list(spec.output_fields),
                "discovery_terms": list(spec.discovery_terms),
            }
            for spec in sorted(self._tools.values(), key=lambda item: item.name)
        ]

    def execute(self, call: ToolCall, context: ToolContext) -> ToolResult:
        started = time.perf_counter()
        spec = self._tools.get(call.name)
        if not spec:
            return ToolResult(
                tool_name=call.name,
                success=False,
                error=f"unknown tool: {call.name}",
                duration_ms=(time.perf_counter() - started) * 1000,
            )
        try:
            data = spec.handler(call.arguments, context)
            return ToolResult(
                tool_name=call.name,
                success=True,
                data=data,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
        except Exception as exc:
            return ToolResult(
                tool_name=call.name,
                success=False,
                error=str(exc),
                duration_ms=(time.perf_counter() - started) * 1000,
            )


def _record_health_metrics(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    text = str(args.get("text") or context.request.text)
    extracted = context.metric_pipeline.extract(
        text,
        user_id=context.request.user_id,
        source=context.request.source,
        measured_at=float(args.get("measured_at") or context.request.timestamp),
    )
    if extracted.issues:
        return {
            "status": "needs_clarification",
            "issues": extracted.issues,
            "recorded": [],
        }
    ids = context.repository.add_measurements(extracted.measurements)
    return {
        "status": "recorded",
        "measurement_ids": ids,
        "recorded": [item.as_dict() for item in extracted.measurements],
        "summary": [measurement_summary(item) for item in extracted.measurements],
    }


def _query_metric_history(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    metric_type = str(args.get("metric_type") or metric_type_from_text(context.request.text) or "")
    if not metric_type:
        raise ValueError("metric_type is required")
    limit = max(1, min(int(args.get("limit", 10)), 100))
    records = context.repository.get_measurements(context.request.user_id, metric_type, limit)
    return {
        "metric_type": metric_type,
        "label": METRIC_LABELS.get(metric_type, metric_type),
        "records": records,
        "count": len(records),
    }


def _analyze_metric_trend(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    metric_type = str(args.get("metric_type") or metric_type_from_text(context.request.text) or "")
    if not metric_type:
        raise ValueError("metric_type is required")
    records = list(reversed(context.repository.get_measurements(context.request.user_id, metric_type, 30)))
    if not records:
        return {"metric_type": metric_type, "count": 0, "trend": "insufficient_data"}
    values = [float(item["primary_value"]) for item in records]
    average = sum(values) / len(values)
    if len(values) < 2:
        direction = "insufficient_data"
        change = 0.0
    else:
        change = values[-1] - values[0]
        tolerance = max(abs(values[0]) * 0.02, 0.2)
        direction = "increasing" if change > tolerance else "decreasing" if change < -tolerance else "stable"
    return {
        "metric_type": metric_type,
        "label": METRIC_LABELS.get(metric_type, metric_type),
        "count": len(records),
        "average": round(average, 2),
        "latest": records[-1],
        "change": round(change, 2),
        "trend": direction,
    }


def _interpret_indicator(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    metric_type = str(args.get("metric_type") or metric_type_from_text(context.request.text) or "")
    records = context.repository.get_measurements(context.request.user_id, metric_type, 1) if metric_type else []
    if not records:
        return {"status": "insufficient_data", "message": "没有找到可解读的指标记录"}
    latest = records[0]
    attention = False
    reason = "当前记录需要结合连续测量、测量场景和个人病史综合判断"
    if metric_type == "blood_pressure":
        attention = float(latest["primary_value"]) >= 140 or float(latest["secondary_value"] or 0) >= 90
        reason = "该次家庭血压记录偏高" if attention else "该次记录未达到本工具的偏高提示阈值"
    elif metric_type == "blood_glucose":
        context_name = latest.get("context")
        threshold = 7.0 if context_name == "fasting" else 11.1
        attention = float(latest["primary_value"]) >= threshold
        reason = "该次血糖记录达到关注阈值" if attention else "该次记录需结合测量场景和连续趋势判断"
    elif metric_type == "heart_rate":
        attention = float(latest["primary_value"]) >= 100
        reason = "该次静息心率可能偏快" if attention else reason
    elif metric_type == "temperature":
        attention = float(latest["primary_value"]) >= 37.3
        reason = "该次体温记录偏高" if attention else reason
    return {
        "status": "attention" if attention else "routine",
        "metric_type": metric_type,
        "record": latest,
        "reason": reason,
        "disclaimer": "单次记录不能替代临床诊断；持续异常或伴随不适时应咨询专业人员。",
    }


def _load_health_profile(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    return {"profile": context.repository.get_profile(context.request.user_id)}


def _update_health_profile(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    category = str(args.get("category") or "basic")
    key = str(args.get("key") or "")
    if not key:
        raise ValueError("profile key is required")
    value = args.get("value")
    context.repository.upsert_profile(context.request.user_id, category, key, value, context.request.source)
    return {"status": "updated", "category": category, "key": key, "value": value}


def _record_medication(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    if not name:
        raise ValueError("medication name is required")
    medication_id = context.repository.add_medication(
        context.request.user_id,
        name=name,
        dosage=str(args.get("dosage") or ""),
        frequency=str(args.get("frequency") or ""),
        reason=str(args.get("reason") or ""),
        source=context.request.source,
    )
    return {
        "status": "recorded",
        "id": medication_id,
        "name": name,
        "dosage": str(args.get("dosage") or ""),
        "frequency": str(args.get("frequency") or ""),
    }


def _list_medications(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    medications = context.repository.list_medications(context.request.user_id)
    return {"medications": medications, "count": len(medications)}


def _medication_uncertainty_guidance(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    medications = context.repository.list_medications(context.request.user_id)
    return {
        "status": "do_not_repeat_without_confirmation",
        "medications": medications,
        "message": (
            "如果无法确认是否已经服药，不要仅凭助手记录自行补服或重复服用。"
            "请先检查当天药盒或纸面记录，并按处方说明联系医生或药师确认；"
            "若可能误服且出现明显不适，请及时联系急救或当地中毒咨询服务。"
        ),
    }


def _check_drug_interaction(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    medications = context.repository.list_medications(context.request.user_id)
    new_drug = str(args.get("new_drug") or "").strip()
    names = [item["name"] for item in medications] + ([new_drug] if new_drug else [])
    return {
        "drugs": names,
        "status": "requires_verified_source" if len(names) >= 2 else "insufficient_drugs",
        "message": (
            "已整理待核对药物清单；系统目前没有接入经过核验的药物相互作用资料，"
            "不能据此自行停药或调整剂量。"
        ),
    }


def _parse_checkup_text(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    report_text = str(args.get("report_text") or context.request.text).strip()
    if not report_text:
        raise ValueError("report_text is required")
    extracted = context.metric_pipeline.extract(report_text, context.request.user_id, "report_text")
    checkup_id = context.repository.add_checkup(
        context.request.user_id,
        report_text=report_text,
        report_date=str(args.get("report_date") or ""),
        hospital=str(args.get("hospital") or ""),
        structured={"measurements": [item.as_dict() for item in extracted.measurements], "issues": extracted.issues},
    )
    measurement_ids = context.repository.add_measurements(extracted.measurements) if not extracted.issues else []
    return {
        "status": "stored",
        "checkup_id": checkup_id,
        "measurement_ids": measurement_ids,
        "issues": extracted.issues,
    }


def _record_lifestyle(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    category = str(args.get("category") or "general")
    value = args.get("value", context.request.text)
    event_id = context.repository.add_lifestyle_event(context.request.user_id, category, value, context.request.source)
    return {"status": "recorded", "id": event_id, "category": category}


def _set_reminder(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    title = str(args.get("title") or "健康提醒").strip()
    schedule = str(args.get("schedule") or "").strip()
    if not schedule:
        raise ValueError("reminder schedule is required")
    reminder_id = context.repository.add_reminder(
        context.request.user_id,
        title=title,
        schedule=schedule,
        reminder_type=str(args.get("reminder_type") or "health"),
        note=str(args.get("note") or ""),
    )
    return {
        "status": "recorded",
        "id": reminder_id,
        "title": title,
        "schedule": schedule,
        "time_expression": str(args.get("time_expression") or ""),
        "interpretation_source": str(args.get("interpretation_source") or "rule_fallback"),
        "confidence": args.get("confidence"),
    }


def _list_reminders(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    reminders = context.repository.list_reminders(context.request.user_id)
    return {"reminders": reminders, "count": len(reminders)}


def _basic_risk_screening(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    measurements = context.repository.get_measurements(context.request.user_id, limit=20)
    flags: list[str] = []
    for item in measurements:
        if item["metric_type"] == "blood_pressure" and (
            float(item["primary_value"]) >= 140 or float(item["secondary_value"] or 0) >= 90
        ):
            flags.append("近期存在偏高血压记录")
        if item["metric_type"] == "blood_glucose" and item.get("context") == "fasting" and float(item["primary_value"]) >= 7.0:
            flags.append("近期存在达到关注阈值的空腹血糖记录")
    return {
        "status": "attention" if flags else "routine",
        "flags": sorted(set(flags)),
        "disclaimer": "这是基于已记录数据的初步筛查，不构成诊断。",
    }


def _generate_lifestyle_advice(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    focus = str(args.get("focus") or "overall")
    generic = {
        "diet": "保持规律饮食，控制过量盐、糖和高油食物，并结合自身疾病与医嘱调整。",
        "exercise": "在身体允许的情况下进行规律、循序渐进的活动；出现胸痛或明显不适应立即停止。",
        "sleep": "保持相对固定的作息，减少睡前刺激，并持续记录睡眠变化。",
        "overall": "建议从规律饮食、适量活动、充足睡眠和持续记录健康指标四方面逐步改善。",
    }
    if focus == "blood_pressure":
        return {
            "focus": focus,
            "advice": (
                "先按正确姿势再测一次，把高压、低压和测量时间告诉我；"
                "日常可以从少吃过咸和腌制食物、规律作息，以及身体允许时做舒缓活动开始。"
            ),
            "medication_boundary": (
                "如果正在服用降压药，请按原处方服用，不要自行加量、减量或停药。"
            ),
            "follow_up": "如果血压反复偏高，请联系医生进一步评估。",
            "emergency_note": (
                "如果出现胸痛伴呼吸困难，或突然说话不清、一侧肢体无力等卒中征象，"
                "请立即呼叫急救。"
            ),
        }
    return {"focus": focus, "advice": generic.get(focus, generic["overall"])}


def _weather_handler(service: WeatherService) -> ToolHandler:
    def query_weather(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        location = str(args.get("location") or "").strip()
        if not location:
            raise ValueError("天气查询需要具体城市或地区")
        return service.current(location)

    return query_weather


def create_health_tool_registry(
    weather_service: WeatherService | None = None,
    weather_enabled: bool = True,
    weather_timeout_seconds: float = 8.0,
) -> ToolRegistry:
    registry = ToolRegistry()
    selected_weather = weather_service or OpenMeteoWeatherService(
        timeout_seconds=weather_timeout_seconds,
        enabled=weather_enabled,
    )
    specs = (
        ToolSpec("record_health_metrics", "记录血压、血糖、体重、心率或体温", _record_health_metrics, "metric", "health:write"),
        ToolSpec("query_metric_history", "查询历史健康指标", _query_metric_history, "metric"),
        ToolSpec("analyze_metric_trend", "分析健康指标趋势", _analyze_metric_trend, "metric"),
        ToolSpec("interpret_health_indicator", "对最近一次健康指标做辅助解读", _interpret_indicator, "metric"),
        ToolSpec("load_health_profile", "加载用户健康档案", _load_health_profile, "profile"),
        ToolSpec("update_health_profile", "更新用户主动提供的健康档案字段", _update_health_profile, "profile", "health:write"),
        ToolSpec("record_medication", "记录用户陈述的当前用药", _record_medication, "medication", "health:write"),
        ToolSpec("list_medications", "列出当前用药记录", _list_medications, "medication"),
        ToolSpec("medication_uncertainty_guidance", "处理无法确认是否已经服药的情况", _medication_uncertainty_guidance, "medication"),
        ToolSpec("check_drug_interaction", "整理需要核对相互作用的药物清单", _check_drug_interaction, "medication"),
        ToolSpec("parse_checkup_text", "保存并结构化体检报告文本", _parse_checkup_text, "checkup", "health:write"),
        ToolSpec("record_lifestyle", "记录饮食、运动或睡眠事件", _record_lifestyle, "lifestyle", "health:write"),
        ToolSpec(
            "set_health_reminder",
            (
                "保存一条经过普通对话模型理解、确定性时间校验的提醒；"
                "title、schedule和note必须来自当前用户请求，技能不得写死示例值"
            ),
            _set_reminder,
            "reminder",
            "health:write",
            ("title", "schedule", "note"),
            ("id", "title", "schedule", "status"),
            ("提醒", "闹钟", "定时"),
        ),
        ToolSpec("list_health_reminders", "列出健康提醒", _list_reminders, "reminder"),
        ToolSpec("basic_health_risk_screening", "根据已有记录执行基础风险筛查", _basic_risk_screening, "risk"),
        ToolSpec("generate_lifestyle_advice", "生成基础饮食、运动或睡眠建议", _generate_lifestyle_advice, "lifestyle"),
        ToolSpec(
            "get_current_weather",
            (
                "使用固定受控接口查询指定城市的当前天气和当日预报；"
                "location必须来自本轮用户原话中的城市或地区，不能在技能中写死"
            ),
            _weather_handler(selected_weather),
            "external_weather",
            "external:weather",
            ("location",),
            (
                "requested_location",
                "location",
                "observed_at",
                "timezone",
                "condition",
                "temperature_c",
                "temperature_max_c",
                "temperature_min_c",
                "precipitation_probability_percent",
                "source",
            ),
            ("天气", "气温", "下雨", "weather", "forecast"),
        ),
    )
    for spec in specs:
        registry.register(spec)
    return registry


def extract_medication_arguments(text: str) -> dict[str, str]:
    patterns = (
        re.compile(r"(?:吃|服用|正在用|现在用)\s*([\u4e00-\u9fa5A-Za-z0-9-]{2,20})"),
        re.compile(r"用药(?:是|为)?\s*([\u4e00-\u9fa5A-Za-z0-9-]{2,20})"),
    )
    name = ""
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            name = match.group(1)
            break
    dosage_match = re.search(r"(每次[^，。；]{1,15}|\d+(?:\.\d+)?\s*(?:片|粒|毫克|mg))", text, re.IGNORECASE)
    frequency_match = re.search(r"(每天[^，。；]{0,10}|每日[^，。；]{0,10}|一天[^，。；]{0,10})", text)
    return {
        "name": name,
        "dosage": dosage_match.group(1) if dosage_match else "",
        "frequency": frequency_match.group(1) if frequency_match else "",
    }
