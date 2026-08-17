from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field

from .models import HealthMeasurement


METRIC_LABELS = {
    "blood_pressure": "血压",
    "blood_glucose": "血糖",
    "weight": "体重",
    "heart_rate": "心率",
    "temperature": "体温",
}


@dataclass(slots=True)
class MetricExtractionResult:
    measurements: list[HealthMeasurement] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return bool(self.measurements) and not self.issues


class MetricPipeline:
    """Extract, normalize and validate common home-care measurements."""

    _bp_patterns = (
        re.compile(r"(?:血压\s*(?:是|为|测得|测了)?\s*)?(\d{2,3})\s*[/／、,，和]\s*(\d{2,3})"),
        re.compile(r"(?:高压|收缩压)\s*(\d{2,3}).{0,8}?(?:低压|舒张压)\s*(\d{2,3})"),
    )
    _glucose_pattern = re.compile(
        r"(?P<context>空腹|餐前|餐后两小时|餐后2小时|餐后一小时|餐后1小时|随机)?"
        r"\s*血糖\s*(?:是|为|测得|测了)?\s*(?P<value>\d{1,3}(?:\.\d+)?)"
        r"\s*(?P<unit>mmol\s*/\s*[lL]|mg\s*/\s*d[lL])?",
        re.IGNORECASE,
    )
    _weight_pattern = re.compile(
        r"体重\s*(?:是|为|测得|测了)?\s*(?P<value>\d{1,3}(?:\.\d+)?)\s*"
        r"(?P<unit>公斤|千克|kg|斤)?",
        re.IGNORECASE,
    )
    _heart_rate_pattern = re.compile(
        r"(?:心率|脉搏)\s*(?:是|为|测得|测了)?\s*(?P<value>\d{2,3}(?:\.\d+)?)\s*"
        r"(?:次每分|次/分|bpm)?",
        re.IGNORECASE,
    )
    _temperature_pattern = re.compile(
        r"(?:体温|温度)\s*(?:是|为|测得|测了)?\s*(?P<value>\d{2}(?:\.\d+)?)\s*"
        r"(?:摄氏度|度|℃|°C)?",
        re.IGNORECASE,
    )

    def extract(
        self,
        text: str,
        user_id: str = "default",
        source: str = "text",
        measured_at: float | None = None,
    ) -> MetricExtractionResult:
        normalized = self._normalize_text(text)
        timestamp = measured_at or time.time()
        event_id = uuid.uuid4().hex
        result = MetricExtractionResult()

        self._extract_blood_pressure(normalized, user_id, source, timestamp, event_id, result)
        self._extract_blood_glucose(normalized, user_id, source, timestamp, event_id, result)
        self._extract_weight(normalized, user_id, source, timestamp, event_id, result)
        self._extract_scalar(
            normalized, self._heart_rate_pattern, "heart_rate", "bpm", (25, 250),
            user_id, source, timestamp, event_id, result,
        )
        self._extract_scalar(
            normalized, self._temperature_pattern, "temperature", "°C", (30, 45),
            user_id, source, timestamp, event_id, result,
        )

        return result

    @staticmethod
    def _normalize_text(text: str) -> str:
        return (
            text.strip()
            .replace("点", ".")
            .replace("每升", "/L")
            .replace("毫摩尔", "mmol")
            .replace("毫克", "mg")
        )

    @staticmethod
    def _measurement(
        metric_type: str,
        primary: float,
        unit: str,
        text: str,
        user_id: str,
        source: str,
        timestamp: float,
        event_id: str,
        *,
        secondary: float | None = None,
        context: str | None = None,
        note: str | None = None,
    ) -> HealthMeasurement:
        return HealthMeasurement(
            metric_type=metric_type,
            primary_value=primary,
            secondary_value=secondary,
            unit=unit,
            context=context,
            measured_at=timestamp,
            user_id=user_id,
            source=source,
            raw_text=text,
            note=note,
            event_id=event_id,
        )

    def _extract_blood_pressure(
        self,
        text: str,
        user_id: str,
        source: str,
        timestamp: float,
        event_id: str,
        result: MetricExtractionResult,
    ) -> None:
        match = next((pattern.search(text) for pattern in self._bp_patterns if pattern.search(text)), None)
        if not match:
            if "血压" in text and not re.search(r"\d{2,3}", text):
                result.issues.append("检测到血压描述，但缺少可识别的收缩压和舒张压数值")
            return
        systolic, diastolic = float(match.group(1)), float(match.group(2))
        if not (60 <= systolic <= 260 and 30 <= diastolic <= 160 and systolic > diastolic):
            result.issues.append(f"血压数值不在合理录入范围：{systolic:g}/{diastolic:g} mmHg")
            return
        result.measurements.append(
            self._measurement(
                "blood_pressure", systolic, "mmHg", text, user_id, source,
                timestamp, event_id, secondary=diastolic, context="unknown",
            )
        )

    def _extract_blood_glucose(
        self,
        text: str,
        user_id: str,
        source: str,
        timestamp: float,
        event_id: str,
        result: MetricExtractionResult,
    ) -> None:
        match = self._glucose_pattern.search(text)
        if not match:
            if "血糖" in text and not re.search(r"血糖.{0,8}\d", text):
                result.issues.append("检测到血糖描述，但缺少可识别的数值")
            return
        value = float(match.group("value"))
        raw_unit = (match.group("unit") or "mmol/L").replace(" ", "").lower()
        note = None
        if raw_unit == "mg/dl":
            note = f"原始值 {value:g} mg/dL"
            value = value / 18.0
        if not 1 <= value <= 35:
            result.issues.append(f"血糖数值不在合理录入范围：{value:g} mmol/L")
            return
        context_map = {
            "空腹": "fasting",
            "餐前": "before_meal",
            "餐后两小时": "after_meal_2h",
            "餐后2小时": "after_meal_2h",
            "餐后一小时": "after_meal_1h",
            "餐后1小时": "after_meal_1h",
            "随机": "random",
        }
        context = context_map.get(match.group("context") or "", "unknown")
        result.measurements.append(
            self._measurement(
                "blood_glucose", round(value, 2), "mmol/L", text, user_id, source,
                timestamp, event_id, context=context, note=note,
            )
        )

    def _extract_weight(
        self,
        text: str,
        user_id: str,
        source: str,
        timestamp: float,
        event_id: str,
        result: MetricExtractionResult,
    ) -> None:
        match = self._weight_pattern.search(text)
        if not match:
            return
        value = float(match.group("value"))
        raw_unit = (match.group("unit") or "kg").lower()
        note = None
        if raw_unit == "斤":
            note = f"原始值 {value:g} 斤"
            value = value / 2.0
        if not 20 <= value <= 300:
            result.issues.append(f"体重数值不在合理录入范围：{value:g} kg")
            return
        result.measurements.append(
            self._measurement(
                "weight", round(value, 2), "kg", text, user_id, source,
                timestamp, event_id, context="unknown", note=note,
            )
        )

    def _extract_scalar(
        self,
        text: str,
        pattern: re.Pattern[str],
        metric_type: str,
        unit: str,
        valid_range: tuple[float, float],
        user_id: str,
        source: str,
        timestamp: float,
        event_id: str,
        result: MetricExtractionResult,
    ) -> None:
        match = pattern.search(text)
        if not match:
            return
        value = float(match.group("value"))
        if not valid_range[0] <= value <= valid_range[1]:
            result.issues.append(f"{METRIC_LABELS[metric_type]}数值不在合理录入范围：{value:g} {unit}")
            return
        result.measurements.append(
            self._measurement(
                metric_type, value, unit, text, user_id, source,
                timestamp, event_id, context="unknown",
            )
        )


def metric_type_from_text(text: str) -> str | None:
    mapping = {
        "blood_pressure": ("血压", "高压", "低压", "收缩压", "舒张压"),
        "blood_glucose": ("血糖",),
        "weight": ("体重",),
        "heart_rate": ("心率", "脉搏"),
        "temperature": ("体温",),
    }
    for metric_type, keywords in mapping.items():
        if any(keyword in text for keyword in keywords):
            return metric_type
    return None


def measurement_summary(measurement: HealthMeasurement | dict[str, object]) -> str:
    if isinstance(measurement, HealthMeasurement):
        data = measurement.as_dict()
    else:
        data = measurement
    metric_type = str(data["metric_type"])
    label = METRIC_LABELS.get(metric_type, metric_type)
    primary = float(data["primary_value"])
    secondary = data.get("secondary_value")
    unit = str(data["unit"])
    if secondary is not None:
        return f"{label}{primary:g}/{float(secondary):g} {unit}"
    context = data.get("context")
    context_label = {
        "fasting": "空腹",
        "before_meal": "餐前",
        "after_meal_1h": "餐后1小时",
        "after_meal_2h": "餐后2小时",
        "random": "随机",
    }.get(str(context), "")
    prefix = context_label if metric_type == "blood_glucose" else ""
    return f"{prefix}{label}{primary:g} {unit}"

