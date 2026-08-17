from __future__ import annotations

import time
from dataclasses import dataclass

from .config import Settings
from .metrics import measurement_summary
from .storage import HealthRepository


@dataclass(slots=True)
class ProactiveCareService:
    repository: HealthRepository
    settings: Settings

    def generate(self, user_id: str, now: float | None = None) -> str | None:
        now = now or time.time()
        last = self.repository.last_care_time(user_id, "metric_followup")
        if last and now - last < self.settings.care_cooldown_hours * 3600:
            return None
        records = self.repository.get_measurements(user_id, limit=20)
        abnormal = next((item for item in records if self._needs_followup(item)), None)
        if not abnormal:
            return None
        summary = measurement_summary(abnormal)
        content = (
            f"想提醒您留意一下，最近记下的{summary}值得继续观察。"
            "方便时可以在相近条件下再测一次，我会接着帮您记；"
            "如果持续异常或身体不舒服，请及时和家人或专业人员联系。"
        )
        self.repository.log_care(user_id, "metric_followup", abnormal["metric_type"], content)
        return content

    @staticmethod
    def _needs_followup(item: dict) -> bool:
        metric = item["metric_type"]
        value = float(item["primary_value"])
        if metric == "blood_pressure":
            return value >= 140 or float(item.get("secondary_value") or 0) >= 90
        if metric == "blood_glucose":
            return value >= (7.0 if item.get("context") == "fasting" else 11.1)
        if metric == "heart_rate":
            return value >= 100 or value < 50
        if metric == "temperature":
            return value >= 37.3
        return False
