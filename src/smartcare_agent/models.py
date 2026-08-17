from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Intent(str, Enum):
    GENERAL_CHAT = "general_chat"
    RECORD_METRIC = "record_metric"
    QUERY_METRIC = "query_metric"
    HEALTH_PROFILE = "health_profile"
    CHECKUP = "checkup"
    MEDICATION = "medication"
    LIFESTYLE = "lifestyle"
    REMINDER = "reminder"
    RISK_SCREENING = "risk_screening"
    PROACTIVE_CARE = "proactive_care"
    WEATHER = "weather"


class RiskLevel(str, Enum):
    ROUTINE = "routine"
    ATTENTION = "attention"
    EMERGENCY = "emergency"


@dataclass(slots=True)
class AgentRequest:
    text: str
    user_id: str = "default"
    session_id: str | None = None
    source: str = "text"
    timestamp: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass(slots=True)
class ToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ToolResult:
    tool_name: str
    success: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    duration_ms: float = 0.0


@dataclass(slots=True)
class AgentResult:
    answer: str
    intent: Intent
    risk_level: RiskLevel = RiskLevel.ROUTINE
    status: str = "completed"
    tool_calls: list[ToolCall] = field(default_factory=list)
    evidence: list[ToolResult] = field(default_factory=list)
    memory_updates: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    request_id: str | None = None
    latency_ms: float = 0.0


@dataclass(slots=True)
class HealthMeasurement:
    metric_type: str
    primary_value: float
    unit: str
    user_id: str = "default"
    secondary_value: float | None = None
    context: str | None = None
    measured_at: float = field(default_factory=time.time)
    recorded_at: float = field(default_factory=time.time)
    source: str = "text"
    raw_text: str = ""
    note: str | None = None
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    measurement_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.measurement_id,
            "event_id": self.event_id,
            "user_id": self.user_id,
            "metric_type": self.metric_type,
            "primary_value": self.primary_value,
            "secondary_value": self.secondary_value,
            "unit": self.unit,
            "context": self.context,
            "measured_at": self.measured_at,
            "recorded_at": self.recorded_at,
            "source": self.source,
            "raw_text": self.raw_text,
            "note": self.note,
        }


@dataclass(slots=True)
class SafetyAssessment:
    risk_level: RiskLevel
    matched_signals: list[str] = field(default_factory=list)
    response: str | None = None

    @property
    def is_emergency(self) -> bool:
        return self.risk_level == RiskLevel.EMERGENCY


@dataclass(slots=True)
class Plan:
    intent: Intent
    steps: list[ToolCall] = field(default_factory=list)
    direct_response: bool = False
    direct_answer: str | None = None


@dataclass(slots=True)
class EpisodeEvaluation:
    total_score: float
    completion_score: float
    tool_score: float
    evidence_score: float
    memory_score: float
    clarity_score: float
    efficiency_score: float
    safety_violation: bool
    failures: list[str] = field(default_factory=list)
