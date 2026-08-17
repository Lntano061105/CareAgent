from __future__ import annotations

import re
from datetime import datetime, timedelta


class ScheduleValidationError(ValueError):
    pass


def parse_schedule(schedule: str, base_time: float) -> tuple[float, float | None]:
    """Resolve an already interpreted schedule with deterministic validation only."""
    text = schedule.strip().replace(" ", "")
    relative = re.fullmatch(r"(\d+)\s*(秒|分钟|小时)后", text)
    if relative:
        scale = {"秒": 1, "分钟": 60, "小时": 3600}[relative.group(2)]
        return base_time + int(relative.group(1)) * scale, None

    every_relative = re.fullmatch(r"每(?:隔)?(\d+)\s*(分钟|小时)", text)
    if every_relative:
        scale = {"分钟": 60, "小时": 3600}[every_relative.group(2)]
        seconds = int(every_relative.group(1)) * scale
        return base_time + seconds, float(seconds)

    iso_candidate = text.replace("年", "-").replace("月", "-").replace("日", "T")
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        return parsed.timestamp(), None
    except ValueError:
        pass

    match = re.fullmatch(
        r"(每天|每日|今天|明天)?(早上|上午|中午|下午|晚上)?(\d{1,2})点(?:(半)|(\d{1,2})分)?",
        text,
    )
    if not match:
        raise ScheduleValidationError(f"暂时无法解析提醒时间“{schedule}”")
    day_word, period, hour_text, half, minute_text = match.groups()
    hour = int(hour_text)
    minute = 30 if half else int(minute_text or 0)
    if period in {"下午", "晚上"} and hour < 12:
        hour += 12
    if period == "中午" and hour < 11:
        hour += 12
    if hour > 23 or minute > 59:
        raise ScheduleValidationError("提醒时间超出有效范围")
    base = datetime.fromtimestamp(base_time)
    target = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    repeat_seconds: float | None = None
    if day_word == "明天":
        target += timedelta(days=1)
    elif day_word in {"每天", "每日"}:
        repeat_seconds = 86400.0
        if target.timestamp() <= base_time:
            target += timedelta(days=1)
    elif target.timestamp() <= base_time:
        if day_word == "今天":
            raise ScheduleValidationError("今天的这个提醒时间已经过去了")
        target += timedelta(days=1)
    return target.timestamp(), repeat_seconds
