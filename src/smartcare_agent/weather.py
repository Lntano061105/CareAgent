from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


class WeatherServiceError(RuntimeError):
    pass


class WeatherService(Protocol):
    def current(self, location: str) -> dict[str, Any]: ...


WEATHER_CODE_TEXT = {
    0: "晴朗",
    1: "大致晴朗",
    2: "多云",
    3: "阴天",
    45: "有雾",
    48: "有雾凇",
    51: "有小毛毛雨",
    53: "有毛毛雨",
    55: "有较强毛毛雨",
    56: "有冻毛毛雨",
    57: "有较强冻毛毛雨",
    61: "有小雨",
    63: "有中雨",
    65: "有大雨",
    66: "有冻雨",
    67: "有较强冻雨",
    71: "有小雪",
    73: "有中雪",
    75: "有大雪",
    77: "有米雪",
    80: "有小阵雨",
    81: "有阵雨",
    82: "有强阵雨",
    85: "有小阵雪",
    86: "有强阵雪",
    95: "有雷暴",
    96: "有雷暴和小冰雹",
    99: "有雷暴和强冰雹",
}


@dataclass(slots=True)
class OpenMeteoWeatherService:
    """Fixed-endpoint, key-free weather adapter.

    Only a validated place name is accepted. Neither a model nor a workflow can
    replace the two service endpoints.
    """

    timeout_seconds: float = 8.0
    enabled: bool = True
    urlopen: Callable[..., Any] = field(default=urllib.request.urlopen, repr=False)

    def current(self, location: str) -> dict[str, Any]:
        place = self._validate_location(location)
        if not self.enabled:
            raise WeatherServiceError("天气查询适配器当前未启用")
        geocoding = self._get_json(
            OPEN_METEO_GEOCODING_URL,
            {
                "name": place,
                "count": 1,
                "language": "zh",
                "format": "json",
            },
        )
        results = geocoding.get("results")
        if not isinstance(results, list) or not results:
            raise WeatherServiceError(f"没有找到“{place}”这个地点")
        matched = dict(results[0])
        try:
            latitude = float(matched["latitude"])
            longitude = float(matched["longitude"])
        except (KeyError, TypeError, ValueError) as exc:
            raise WeatherServiceError("天气地点服务返回的信息不完整") from exc

        forecast = self._get_json(
            OPEN_METEO_FORECAST_URL,
            {
                "latitude": latitude,
                "longitude": longitude,
                "current": (
                    "temperature_2m,apparent_temperature,relative_humidity_2m,"
                    "precipitation,weather_code,wind_speed_10m"
                ),
                "daily": (
                    "temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max"
                ),
                "timezone": "auto",
                "forecast_days": 1,
            },
        )
        current = forecast.get("current")
        daily = forecast.get("daily")
        if not isinstance(current, dict) or not isinstance(daily, dict):
            raise WeatherServiceError("天气服务没有返回当前天气")
        code = self._integer(current.get("weather_code"))
        resolved_location = " ".join(
            str(value).strip()
            for value in (matched.get("country"), matched.get("admin1"), matched.get("name"))
            if str(value or "").strip()
        )
        return {
            "status": "ok",
            "requested_location": place,
            "location": resolved_location or place,
            "observed_at": str(current.get("time") or ""),
            "timezone": str(forecast.get("timezone") or ""),
            "condition": WEATHER_CODE_TEXT.get(code, "天气状况暂未分类"),
            "weather_code": code,
            "temperature_c": self._number(current.get("temperature_2m")),
            "apparent_temperature_c": self._number(current.get("apparent_temperature")),
            "relative_humidity_percent": self._number(current.get("relative_humidity_2m")),
            "precipitation_mm": self._number(current.get("precipitation")),
            "wind_speed_kmh": self._number(current.get("wind_speed_10m")),
            "temperature_max_c": self._first_number(daily.get("temperature_2m_max")),
            "temperature_min_c": self._first_number(daily.get("temperature_2m_min")),
            "precipitation_probability_percent": self._first_number(
                daily.get("precipitation_probability_max")
            ),
            "source": "Open-Meteo",
        }

    def _get_json(self, endpoint: str, query: dict[str, Any]) -> dict[str, Any]:
        url = endpoint + "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "SmartCare-Agent/0.1"},
            method="GET",
        )
        try:
            with self.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise WeatherServiceError(f"天气服务请求失败（HTTP {exc.code}）") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise WeatherServiceError("天气服务连接失败") from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise WeatherServiceError("天气服务返回格式无效") from exc
        if not isinstance(payload, dict):
            raise WeatherServiceError("天气服务返回格式无效")
        return payload

    @staticmethod
    def _validate_location(location: str) -> str:
        place = str(location or "").strip(" ，。！？?\t\r\n")
        if not 1 < len(place) <= 40:
            raise WeatherServiceError("请提供具体城市或地区名称")
        if re.search(r"[\x00-\x1f]", place) or "://" in place:
            raise WeatherServiceError("地点名称格式无效")
        return place

    @staticmethod
    def _number(value: Any) -> float | int | None:
        if value is None:
            return None
        number = float(value)
        return int(number) if number.is_integer() else number

    @classmethod
    def _first_number(cls, value: Any) -> float | int | None:
        if not isinstance(value, list) or not value:
            return None
        return cls._number(value[0])

    @staticmethod
    def _integer(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return -1

