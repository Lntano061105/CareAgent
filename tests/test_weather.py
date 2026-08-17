from __future__ import annotations

import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from smartcare_agent.agent import CareAgent
from smartcare_agent.capabilities import PENDING_DIALOGUE_STATE_KEY
from smartcare_agent.config import Settings
from smartcare_agent.metrics import MetricPipeline
from smartcare_agent.model_gateway import NullTextModel
from smartcare_agent.models import AgentRequest, Intent
from smartcare_agent.skill_runtime import (
    SkillSecurityScanner,
    SkillSynthesisError,
    build_capability_plan,
)
from smartcare_agent.storage import HealthRepository
from smartcare_agent.tools import create_health_tool_registry
from smartcare_agent.weather import (
    OPEN_METEO_FORECAST_URL,
    OPEN_METEO_GEOCODING_URL,
    OpenMeteoWeatherService,
    WeatherServiceError,
)


def planned_weather_response(
    user_prompt: str,
    workflow: dict,
    *,
    ensure_ascii: bool = False,
) -> str:
    payload = json.loads(user_prompt)
    plan = build_capability_plan(
        str(payload.get("requirement") or "查询天气"),
        workflow,
        list(payload.get("required_tools") or []),
        list(payload.get("available_tools") or []),
    )
    return json.dumps({"plan": plan, "workflow": workflow}, ensure_ascii=ensure_ascii)


class FakeResponse:
    def __init__(self, payload: dict):
        self.payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self) -> bytes:
        return self.payload


class RecordingOpener:
    def __init__(self, payloads: list[dict]):
        self.payloads = list(payloads)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        return FakeResponse(self.payloads.pop(0))


class FakeWeatherService:
    def __init__(self, error: str = ""):
        self.error = error
        self.locations: list[str] = []

    def current(self, location: str):
        self.locations.append(location)
        if self.error:
            raise WeatherServiceError(self.error)
        return {
            "status": "ok",
            "requested_location": location,
            "location": f"中国 广东 {location}",
            "observed_at": "2026-08-16T19:15",
            "timezone": "Asia/Shanghai",
            "condition": "多云",
            "weather_code": 2,
            "temperature_c": 29,
            "temperature_max_c": 32,
            "temperature_min_c": 26,
            "precipitation_probability_percent": 40,
            "source": "Open-Meteo",
        }


class WeatherConversationModel:
    def __init__(self, warm: bool = False):
        self.warm = warm
        self.system_prompts: list[str] = []
        self.gap_calls = 0
        self.selection_calls = 0

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        self.system_prompts.append(system_prompt)
        if "能力缺口分析伙伴" in system_prompt:
            self.gap_calls += 1
            request = str(json.loads(user_prompt)["request"])
            return json.dumps({
                "create": "天气" in request,
                "tool_names": ["get_current_weather"],
                "capability_title": "天气查询与生活关怀",
                "confidence": 0.97,
            }, ensure_ascii=False)
        if "受限意图选择器" in system_prompt:
            self.selection_calls += 1
            payload = json.loads(user_prompt)
            request = str(payload["request"])
            actions = {
                item["action"]
                for item in payload["candidates"][0]["actions"]
            }
            location = next((name for name in ("深圳", "香港") if name in request), "")
            action = "query_weather" if location else "ask_location"
            if action not in actions:
                action = next(iter(actions))
            return json.dumps({
                "matched": True,
                "capability_name": payload["candidates"][0]["capability_name"],
                "action": action,
                "confidence": 0.97,
                "slots": {"location": location} if location else {},
            }, ensure_ascii=False)
        if "只负责把已经核验的工具结果改写成自然中文" in system_prompt and self.warm:
            return (
                "中国 广东 深圳现在多云，气温29度。今天最高32度、最低26度，"
                "最高降水概率40%。出门带把伞，心里更踏实。"
            )
        return None


class ContextAwareFallbackWeatherModel(WeatherConversationModel):
    """Forces the post-answer capability path, then uses only pending task context."""

    def __init__(self):
        super().__init__(warm=True)
        self.selector_payloads: list[dict] = []
        self.polish_payloads: list[dict] = []

    def complete(self, system_prompt: str, user_prompt: str) -> str | None:
        self.system_prompts.append(system_prompt)
        if "能力缺口分析伙伴" in system_prompt:
            self.gap_calls += 1
            return json.dumps({
                "create": False,
                "tool_names": [],
                "capability_title": "",
                "confidence": 0.91,
            }, ensure_ascii=False)
        if "受限意图选择器" in system_prompt:
            self.selection_calls += 1
            payload = json.loads(user_prompt)
            self.selector_payloads.append(payload)
            request = str(payload["request"])
            candidate = payload["candidates"][0]
            pending = dict(candidate.get("pending_context") or {})
            actions = {item["action"] for item in candidate["actions"]}
            location = next((name for name in ("深圳", "香港") if name in request), "")
            original = str(pending.get("original_request") or "")
            if location and "天气" in original and "query_weather" in actions:
                return json.dumps({
                    "matched": True,
                    "capability_name": candidate["capability_name"],
                    "action": "query_weather",
                    "confidence": 0.98,
                    "slots": {"location": location},
                }, ensure_ascii=False)
            if "天气" in request and "ask_location" in actions:
                return json.dumps({
                    "matched": True,
                    "capability_name": candidate["capability_name"],
                    "action": "ask_location",
                    "confidence": 0.97,
                    "slots": {},
                }, ensure_ascii=False)
            return json.dumps({
                "matched": False,
                "capability_name": "",
                "action": "",
                "confidence": 0.95,
                "slots": {},
            }, ensure_ascii=False)
        if "长期陪伴居家老人" in system_prompt:
            return "这件事我目前不能直接完成。"
        if "只负责把已经核验的工具结果改写成自然中文" in system_prompt:
            self.polish_payloads.append(json.loads(user_prompt))
            return (
                "中国 广东 深圳现在多云，气温29度。今天最高32度、最低26度，"
                "最高降水概率40%。出门带把伞，心里更踏实。"
            )
        return None


class WeatherPolishOmitsUmbrellaModel(WeatherConversationModel):
    def complete(self, system_prompt: str, user_prompt: str) -> str | None:
        if "只负责把已经核验的工具结果改写成自然中文" in system_prompt:
            return (
                "中国 广东 深圳现在多云，气温29度。"
                "今天最高32度、最低26度，最高降水概率40%。"
            )
        return super().complete(system_prompt, user_prompt)


class WeatherSkillModel:
    def __init__(self, bad_first: bool = False):
        self.synthesis_calls = 0
        self.review_calls = 0
        self.bad_first = bad_first

    def complete(self, system_prompt: str, user_prompt: str) -> str | None:
        if "受限声明式技能合成器" in system_prompt:
            self.synthesis_calls += 1
            if self.bad_first and self.synthesis_calls == 1:
                return planned_weather_response(user_prompt, {
                    "schema_version": 1,
                    "title": "只会追问地点的错误天气技能",
                    "description": "错误候选：无论用户是否提供城市都只追问地点",
                    "permissions": [],
                    "routes": [{
                        "action": "ask_location",
                        "match": {"contains_any": ["天气", "气温", "下雨"]},
                        "extractor": "none",
                        "steps": [{
                            "op": "respond",
                            "template": "好的，您想查询哪个城市或地区的天气呢？",
                        }],
                    }],
                }, ensure_ascii=False)
            return planned_weather_response(user_prompt, {
                "schema_version": 1,
                "title": "天气查询与生活关怀",
                "description": "根据用户每次提供的城市查询天气，缺少城市时先自然追问",
                "permissions": ["external:weather"],
                "routes": [
                    {
                        "action": "query_weather",
                        "match": {"contains_any": ["天气", "气温", "下雨"]},
                        "extractor": "none",
                        "steps": [
                            {
                                "op": "tool.call",
                                "tool": "get_current_weather",
                                "arguments": {"location": "$location"},
                                "save_as": "weather",
                            },
                            {"op": "respond", "template": "我已经查到您关心的天气了。"},
                        ],
                    },
                    {
                        "action": "ask_location",
                        "match": {"contains_any": ["天气", "气温", "下雨"]},
                        "extractor": "none",
                        "steps": [{
                            "op": "respond",
                            "template": "可以的。您想查哪个城市或地区的天气？",
                        }],
                    },
                ],
            }, ensure_ascii=False)
        if "陪伴技能体验共创伙伴" in system_prompt:
            self.review_calls += 1
            return json.dumps({
                "passed": True,
                "blocking": False,
                "issues": [],
                "revision_feedback": "",
            }, ensure_ascii=False)
        return None


class WeatherTests(unittest.TestCase):
    def test_weather_umbrella_question_survives_polish_that_omits_the_advice(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService()
            repository = HealthRepository(Path(directory) / "weather_umbrella_fallback.db")
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                WeatherPolishOmitsUmbrellaModel(),
                skill_model=WeatherSkillModel(),
            )
            try:
                result = agent.run(AgentRequest(
                    "深圳今天天气怎么样，出门要带伞吗？",
                    user_id="weather_umbrella_user",
                ))

                self.assertEqual(result.status, "completed")
                self.assertEqual(service.locations, ["深圳"])
                self.assertIn("40%", result.answer)
                self.assertIn("伞", result.answer)
            finally:
                agent.close()

    def test_post_answer_weather_skill_keeps_minimal_pending_context_for_city_followup(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService()
            repository = HealthRepository(Path(directory) / "weather_pending_context.db")
            conversation_model = ContextAwareFallbackWeatherModel()
            skill_model = WeatherSkillModel()
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                conversation_model,
                skill_model=skill_model,
            )
            try:
                first = agent.run(AgentRequest(
                    "今天天气怎么样，我出门要不要带伞？",
                    user_id="weather_context_user",
                ))

                self.assertEqual(first.status, "completed")
                self.assertIn("城市", first.answer)
                self.assertNotIn("目前不能", first.answer)
                self.assertEqual(service.locations, [])
                jobs = repository.list_capability_jobs("weather_context_user")
                self.assertEqual(len(jobs), 1)
                self.assertEqual(jobs[0]["status"], "completed")
                capability_name = str(jobs[0]["capability_name"])
                pending = repository.get_capability_state(
                    "weather_context_user",
                    capability_name,
                    PENDING_DIALOGUE_STATE_KEY,
                )
                self.assertEqual(
                    pending["original_request"],
                    "今天天气怎么样，我出门要不要带伞？",
                )
                self.assertIn("城市", pending["assistant_follow_up"])
                self.assertEqual(pending["expected_inputs"], ["location"])

                second = agent.run(AgentRequest(
                    "我在深圳。",
                    user_id="weather_context_user",
                    session_id=first.session_id,
                ))

                self.assertEqual(second.intent, Intent.WEATHER)
                self.assertEqual(service.locations, ["深圳"])
                self.assertEqual(second.evidence[0].tool_name, "get_current_weather")
                self.assertIn("深圳", second.answer)
                self.assertIn("带把伞", second.answer)
                self.assertEqual(
                    conversation_model.polish_payloads[-1]["conversation_task_context"]["original_request"],
                    "今天天气怎么样，我出门要不要带伞？",
                )
                self.assertIsNone(repository.get_capability_state(
                    "weather_context_user",
                    capability_name,
                    PENDING_DIALOGUE_STATE_KEY,
                ))
                selector_context = conversation_model.selector_payloads[-1]["candidates"][0]["pending_context"]
                self.assertEqual(
                    set(selector_context),
                    {"original_request", "assistant_follow_up", "expected_inputs"},
                )
                self.assertNotIn("最近对话", json.dumps(selector_context, ensure_ascii=False))
            finally:
                agent.close()

    def test_pending_weather_context_is_not_shared_with_another_user(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService()
            repository = HealthRepository(Path(directory) / "weather_context_isolation.db")
            conversation_model = ContextAwareFallbackWeatherModel()
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                conversation_model,
                skill_model=WeatherSkillModel(),
            )
            try:
                first = agent.run(AgentRequest(
                    "今天天气怎么样？",
                    user_id="weather_context_owner",
                ))
                self.assertIn("城市", first.answer)

                other = agent.run(AgentRequest(
                    "我在深圳。",
                    user_id="weather_context_other",
                ))

                self.assertEqual(other.intent, Intent.GENERAL_CHAT)
                self.assertEqual(service.locations, [])
                other_payload = conversation_model.selector_payloads[-1]
                self.assertNotIn(
                    "pending_context",
                    other_payload["candidates"][0],
                )
            finally:
                agent.close()

    def test_fixed_weather_adapter_geocodes_then_queries_forecast(self):
        opener = RecordingOpener([
            {
                "results": [{
                    "name": "香港",
                    "admin1": "香港",
                    "country": "中国",
                    "latitude": 22.3193,
                    "longitude": 114.1694,
                }]
            },
            {
                "timezone": "Asia/Hong_Kong",
                "current": {
                    "time": "2026-08-16T19:15",
                    "temperature_2m": 28.4,
                    "apparent_temperature": 32.1,
                    "relative_humidity_2m": 82,
                    "precipitation": 0,
                    "weather_code": 2,
                    "wind_speed_10m": 13.2,
                },
                "daily": {
                    "temperature_2m_max": [31],
                    "temperature_2m_min": [26],
                    "precipitation_probability_max": [40],
                },
            },
        ])
        service = OpenMeteoWeatherService(urlopen=opener)

        result = service.current("香港")

        self.assertEqual(result["condition"], "多云")
        self.assertEqual(result["temperature_c"], 28.4)
        self.assertEqual(result["source"], "Open-Meteo")
        first_url = opener.requests[0][0].full_url
        second_url = opener.requests[1][0].full_url
        self.assertTrue(first_url.startswith(OPEN_METEO_GEOCODING_URL + "?"))
        self.assertTrue(second_url.startswith(OPEN_METEO_FORECAST_URL + "?"))
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(first_url).query)["name"], ["香港"])

    def test_weather_without_location_builds_skill_then_accepts_city_followup(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService()
            repository = HealthRepository(Path(directory) / "weather_followup.db")
            conversation_model = WeatherConversationModel()
            skill_model = WeatherSkillModel()
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                conversation_model,
                skill_model=skill_model,
            )
            try:
                first = agent.run(AgentRequest("今天天气怎么样？", user_id="weather_user"))
                self.assertEqual(first.intent, Intent.GENERAL_CHAT)
                self.assertIn("城市", first.answer)
                self.assertEqual(service.locations, [])
                self.assertTrue(first.memory_updates.get("capability_job_id"))
                self.assertEqual(len(repository.list_active_capabilities()), 1)
                self.assertEqual(skill_model.synthesis_calls, 1)

                second = agent.run(AgentRequest(
                    "深圳",
                    user_id="weather_user",
                    session_id=first.session_id,
                ))
                self.assertEqual(second.intent, Intent.WEATHER)
                self.assertEqual(service.locations, ["深圳"])
                self.assertEqual(second.tool_calls[0].name, "dynamic_capability_runtime")
                self.assertEqual(second.tool_calls[1].name, "get_current_weather")
                self.assertIn("中国 广东 深圳现在多云", second.answer)
                self.assertIn("29℃", second.answer)
                self.assertIn("40%", second.answer)
                self.assertEqual(len(repository.list_capability_jobs("weather_user")), 1)
            finally:
                agent.close()

    def test_weather_with_city_creates_dynamic_skill_and_queries_in_same_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService()
            repository = HealthRepository(Path(directory) / "weather_direct.db")
            conversation_model = WeatherConversationModel()
            skill_model = WeatherSkillModel()
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                conversation_model,
                skill_model=skill_model,
            )
            try:
                result = agent.run(AgentRequest("深圳今天天气怎么样？", user_id="weather_user"))
                self.assertEqual(result.status, "completed")
                self.assertEqual(service.locations, ["深圳"])
                self.assertEqual(result.evidence[0].data["source"], "Open-Meteo")
                self.assertEqual(result.evidence[0].tool_name, "get_current_weather")
                self.assertTrue(result.memory_updates.get("capability_job_id"))
                self.assertEqual(len(repository.list_active_capabilities()), 1)
                job = repository.list_capability_jobs("weather_user")[0]
                self.assertEqual(job["status"], "completed")
                stages = [
                    item["stage"]
                    for item in repository.list_capability_build_events(str(job["id"]))
                ]
                self.assertIn("capability_gap_analysis", stages)
                self.assertIn("synthesize_workflow", stages)
                self.assertIn("sandbox_test", stages)
                self.assertIn("permission_security_scan", stages)
                self.assertIn("hot_load", stages)
                self.assertEqual(conversation_model.gap_calls, 1)
                self.assertGreaterEqual(conversation_model.selection_calls, 1)
                self.assertEqual(skill_model.synthesis_calls, 1)
            finally:
                agent.close()

    def test_bad_weather_candidate_fails_user_simulation_then_is_revised(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService()
            repository = HealthRepository(Path(directory) / "weather_simulation_revision.db")
            conversation_model = WeatherConversationModel()
            skill_model = WeatherSkillModel(bad_first=True)
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                conversation_model,
                skill_model=skill_model,
            )
            try:
                result = agent.run(AgentRequest("深圳今天的天气怎么样？", user_id="weather_user"))

                self.assertEqual(result.status, "completed")
                self.assertEqual(service.locations, ["深圳"])
                self.assertEqual(skill_model.synthesis_calls, 2)
                job = repository.list_capability_jobs("weather_user")[0]
                events = repository.list_capability_build_events(str(job["id"]))
                plan_events = [
                    item for item in events if item["stage"] == "plan_workflow_validation"
                ]
                self.assertEqual(
                    [item["status"] for item in plan_events],
                    ["failed", "completed"],
                )
                self.assertIn(
                    "实际调用的工具不一致",
                    plan_events[0]["detail"]["error"],
                )
                simulation_events = [item for item in events if item["stage"] == "dialogue_simulation"]
                self.assertEqual([item["status"] for item in simulation_events], ["completed"])
                completed = simulation_events[0]["detail"]
                self.assertEqual(completed["mode"], "multi_turn_stubbed_user_simulation")
                self.assertEqual(
                    [item["turn"] for item in completed["journeys"]],
                    ["missing_input", "complete_input"],
                )
                self.assertTrue(any(item["stage"] == "candidate_revision" for item in events))
            finally:
                agent.close()

    def test_startup_audit_deactivates_old_weather_skill_that_never_calls_weather_tool(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = HealthRepository(Path(directory) / "weather_startup_audit.db")
            capability_name = "legacy_broken_weather"
            repository.activate_dynamic_capability(
                capability_name,
                "declarative_workflow",
                {
                    "requirement": "查询今天的天气",
                    "workflow": {
                        "schema_version": 1,
                        "title": "旧错误天气技能",
                        "description": "只会追问地点，不能查询天气",
                        "permissions": [],
                        "routes": [{
                            "action": "ask_location",
                            "match": {"contains_any": ["天气"]},
                            "extractor": "none",
                            "steps": [{
                                "op": "respond",
                                "template": "请问您想查询哪个城市的天气？",
                            }],
                        }],
                    },
                },
            )
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=FakeWeatherService()),
                WeatherConversationModel(),
                skill_model=WeatherSkillModel(),
            )
            try:
                self.assertFalse(agent.capabilities.is_active(capability_name))
                self.assertEqual(repository.list_active_capabilities(), [])
                row = repository._fetchone(
                    "SELECT status, error FROM dynamic_capabilities WHERE name = ?",
                    (capability_name,),
                )
                self.assertEqual(row["status"], "inactive")
                self.assertIn("启动审计停用旧技能", row["error"])
                self.assertIn("没有路由调用必需工具", row["error"])
            finally:
                agent.close()

    def test_weather_polish_adds_grounded_companion_care(self):
        with tempfile.TemporaryDirectory() as directory:
            model = WeatherConversationModel(warm=True)
            skill_model = WeatherSkillModel()
            repository = HealthRepository(Path(directory) / "weather_warm.db")
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=FakeWeatherService()),
                model,
                skill_model=skill_model,
            )
            try:
                result = agent.run(AgentRequest("深圳天气怎么样？", user_id="weather_user"))
                self.assertIn("出门带把伞，心里更踏实", result.answer)
                self.assertTrue(any("不要写成机械播报" in item for item in model.system_prompts))
                self.assertIn("29", result.answer)
                self.assertIn("40%", result.answer)
            finally:
                agent.close()

    def test_weather_service_failure_is_reported_as_attempted_not_invented(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService("天气服务连接失败")
            repository = HealthRepository(Path(directory) / "weather_failure.db")
            conversation_model = WeatherConversationModel()
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                conversation_model,
                skill_model=WeatherSkillModel(),
            )
            try:
                result = agent.run(AgentRequest("香港天气怎么样？", user_id="weather_user"))
                self.assertEqual(result.status, "failed")
                self.assertIn("已经尝试查询", result.answer)
                self.assertNotIn("多云", result.answer)
                self.assertEqual(result.evidence[0].error, "天气服务连接失败")
            finally:
                agent.close()

    def test_weather_is_not_directly_routed_when_models_are_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FakeWeatherService()
            repository = HealthRepository(Path(directory) / "weather_no_fixed_route.db")
            agent = CareAgent(
                Settings(database_path=repository.path),
                repository,
                create_health_tool_registry(weather_service=service),
                NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                result = agent.run(AgentRequest("深圳天气怎么样？", user_id="weather_user"))
                self.assertEqual(result.intent, Intent.GENERAL_CHAT)
                self.assertEqual(service.locations, [])
                self.assertFalse(repository.list_active_capabilities())
                self.assertFalse(repository.list_capability_jobs("weather_user"))
            finally:
                agent.close()

    def test_dynamic_weather_tool_requires_external_weather_permission(self):
        scanner = SkillSecurityScanner(create_health_tool_registry(
            weather_service=FakeWeatherService()
        ).catalog())
        workflow = {
            "schema_version": 1,
            "title": "天气查询",
            "description": "查询用户明确给出的城市天气",
            "permissions": ["health:read"],
            "routes": [{
                "action": "query_weather",
                "match": {"contains_any": ["天气"]},
                "extractor": "none",
                "steps": [
                    {
                        "op": "tool.call",
                        "tool": "get_current_weather",
                        "arguments": {"location": "$location"},
                        "save_as": "weather",
                    },
                    {"op": "respond", "template": "已经查询到天气结果。"},
                ],
            }],
        }

        with self.assertRaisesRegex(SkillSynthesisError, "external:weather"):
            scanner.validate(workflow)
        workflow["permissions"] = ["external:weather"]
        self.assertEqual(scanner.validate(workflow), workflow)
        workflow["routes"][0]["steps"][0]["arguments"]["location"] = "深圳"
        with self.assertRaisesRegex(SkillSynthesisError, "不能写死"):
            scanner.validate(workflow)


if __name__ == "__main__":
    unittest.main()
