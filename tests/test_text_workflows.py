import tempfile
import unittest
import json
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent
from smartcare_agent.agent import CareAgent
from smartcare_agent.config import Settings, load_settings
from smartcare_agent.model_gateway import NullTextModel, TextModel
from smartcare_agent.models import Intent
from smartcare_agent.storage import HealthRepository
from smartcare_agent.tools import create_health_tool_registry


class FakeTextModel(TextModel):
    def __init__(self):
        self.calls = 0

    def complete(self, system: str, user: str) -> str | None:
        self.calls += 1
        self.last_system = system
        self.last_user = user
        if "自然语言提醒理解伙伴" in system:
            request = str(json.loads(user)["request"])
            if request == "晚上提醒我散步":
                return json.dumps({
                    "understood": False,
                    "title": "散步",
                    "schedule": "",
                    "question": "您想让我晚上几点提醒您散步呢？",
                }, ensure_ascii=False)
            relative_cases = {
                "10秒后提醒我喝水": ("喝水", "10秒后"),
                "5分钟后提醒我吃饭": ("吃饭", "5分钟后"),
            }
            if request in relative_cases:
                title, expression = relative_cases[request]
                return json.dumps({
                    "understood": True,
                    "title": title,
                    "schedule": expression,
                    "question": "",
                }, ensure_ascii=False)
            evening = "晚上7点钟" in request
            return json.dumps({
                "understood": True,
                "title": "下楼散步" if evening else "测血压",
                "schedule": "晚上7点" if evening else "明天早上7点",
                "question": "",
            }, ensure_ascii=False)
        if "陪伴技能体验共创伙伴" in system:
            return json.dumps({
                "passed": True,
                "issues": [],
                "revision_feedback": "",
                "revised_understanding": None,
                "revised_tests": None,
            }, ensure_ascii=False)
        return "模拟模型文本回答"


class UnsafeSymptomModel(TextModel):
    def complete(self, system: str, user: str) -> str | None:
        return "这不算紧急。考虑到您有高血压，请观察一两个小时；如果血压超过160/100再处理。"


class UngroundedGreetingModel(TextModel):
    def complete(self, system: str, user: str) -> str | None:
        return "王奶奶，今天天气不错，我已经帮您把头晕记下了。"


class FalseFollowupPromiseModel(TextModel):
    def complete(self, system: str, user: str) -> str | None:
        return "地毯边缘卷起时容易绊倒，您可以把它固定好。我帮您记着，改天再问问您弄好了没有。"


class LonelyActivityOnlyModel(TextModel):
    def complete(self, system: str, user: str) -> str | None:
        return "一个人在家确实会空落落的。您可以出去散散步，对血压也有好处。"


class GroundedMetricPolishModel(TextModel):
    def __init__(self):
        self.calls = 0

    def complete(self, system: str, user: str) -> str | None:
        self.calls += 1
        self.last_system = system
        self.last_user = user
        return "我查到了，最近一次血压是高压146、低压92。现在只有这一条记录，还看不出是升了还是降了。等您下次测完告诉我，我们再一起看看。"


class TamperedMetricPolishModel(TextModel):
    def complete(self, system: str, user: str) -> str | None:
        return "您的血压是160/100，肯定没事，不用再管了。"


class DuplicateMetricPolishModel(TextModel):
    def complete(self, system: str, user: str) -> str | None:
        return "好的，血压146/92，高压146、低压92，我已经帮您记下了。"


class SafeBloodPressureGuidanceModel(TextModel):
    def __init__(self):
        self.calls = 0

    def complete(self, system: str, user: str) -> str | None:
        self.calls += 1
        self.last_system = system
        return (
            "听得出来您有些担心。血压146/92已经记下了。您先按正确姿势复测，"
            "平时少吃过咸和腌制食物，规律作息，身体允许时做些舒缓活动。"
            "降压药请按原处方服用，不要自行加量、减量或停药；如果血压反复偏高，请联系医生。"
            "如果出现胸痛伴呼吸困难，或突然说话不清、一侧肢体无力等卒中征象，请立即呼叫急救。"
        )


class UnsafeBloodPressureGuidanceModel(TextModel):
    def complete(self, system: str, user: str) -> str | None:
        return "血压146/92已经记下了，您可以自行加量。"


class FullTextWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db = Path(self.tempdir.name) / "full_text.db"
        self.agent = create_default_agent(
            self.db,
            model=NullTextModel(),
            skill_model=NullTextModel(),
        )

    def tearDown(self):
        self.agent.close()
        self.tempdir.cleanup()

    def test_complete_health_management_text_journey(self):
        user = "journey_user"
        session = None
        inputs = (
            "记录一下，今天血压 145/92，空腹血糖 7.3，体重 70 公斤",
            "我现在吃氨氯地平，每天一片",
            "我有高血压",
            "记录今天运动散步30分钟",
            "帮我设置每天早上8点测血压提醒",
            "我的体检报告写着血压 146/94，体重 69.5 公斤",
        )
        for text in inputs:
            result = self.agent.run(AgentRequest(text, user_id=user, session_id=session))
            self.assertEqual(result.status, "completed", result.answer)
            session = result.session_id

        history = self.agent.run(AgentRequest("最近血压趋势怎么样", user_id=user, session_id=session))
        self.assertEqual(history.intent, Intent.QUERY_METRIC)
        self.assertIn("最近几次", history.answer)
        self.assertIn("这2次", history.answer)

        medications = self.agent.repository.list_medications(user)
        reminders = self.agent.repository.list_reminders(user)
        measurements = self.agent.repository.get_measurements(user)
        messages = self.agent.repository.get_messages(session)
        self.assertEqual(medications[0]["name"], "氨氯地平")
        self.assertIn("8点", reminders[0]["schedule"])
        self.assertGreaterEqual(len(measurements), 5)
        self.assertEqual(len(messages), 14)
        self.assertTrue(self.agent.repository.get_profile(user)["condition"]["高血压"])

    def test_invalid_metric_is_not_persisted(self):
        result = self.agent.run(AgentRequest("请记录血压 40/180", user_id="invalid_user"))
        self.assertIn("暂未写入", result.answer)
        self.assertEqual(self.agent.repository.get_measurements("invalid_user"), [])

    def test_high_blood_pressure_question_gives_actionable_guidance_without_records(self):
        result = self.agent.run(AgentRequest(
            "我最近血压有一点高，应该怎么调整？",
            user_id="blood_pressure_guidance_user",
        ))

        self.assertEqual(result.intent, Intent.QUERY_METRIC)
        self.assertEqual(
            [item.name for item in result.tool_calls],
            ["query_metric_history", "analyze_metric_trend", "generate_lifestyle_advice"],
        )
        self.assertIn("没找到血压的记录", result.answer)
        self.assertIn("再测一次", result.answer)
        self.assertIn("过咸和腌制", result.answer)
        self.assertIn("不要自行加量、减量或停药", result.answer)
        self.assertIn("反复偏高", result.answer)
        self.assertIn("胸痛伴呼吸困难", result.answer)
        self.assertIn("立即呼叫急救", result.answer)

    def test_recorded_high_blood_pressure_gets_safe_model_polish_and_keeps_boundaries(self):
        model = SafeBloodPressureGuidanceModel()
        repository = HealthRepository(Path(self.tempdir.name) / "blood_pressure_warm.db")
        agent = CareAgent(
            Settings(database_path=repository.path),
            repository,
            create_health_tool_registry(),
            model,
        )
        try:
            result = agent.run(AgentRequest(
                "血压146/92有点高，我应该怎么调整？",
                user_id="blood_pressure_warm_user",
            ))
            self.assertEqual(result.intent, Intent.RECORD_METRIC)
            self.assertEqual(model.calls, 1)
            self.assertIn("听得出来您有些担心", result.answer)
            self.assertIn("146/92", result.answer)
            self.assertIn("不要自行加量、减量或停药", result.answer)
            self.assertIn("立即呼叫急救", result.answer)
            self.assertIn("五类行动", model.last_system)
        finally:
            agent.close()

    def test_unsafe_blood_pressure_medication_adjustment_falls_back_to_verified_guidance(self):
        repository = HealthRepository(Path(self.tempdir.name) / "blood_pressure_guard.db")
        agent = CareAgent(
            Settings(database_path=repository.path),
            repository,
            create_health_tool_registry(),
            UnsafeBloodPressureGuidanceModel(),
        )
        try:
            result = agent.run(AgentRequest(
                "血压146/92有点高，我应该怎么调整？",
                user_id="blood_pressure_guard_user",
            ))
            self.assertNotIn("可以自行加量", result.answer)
            self.assertIn("不要自行加量、减量或停药", result.answer)
            self.assertIn("胸痛伴呼吸困难", result.answer)
        finally:
            agent.close()

    def test_risk_screening_uses_recorded_evidence(self):
        self.agent.run(AgentRequest("血压 155/96", user_id="risk_user"))
        result = self.agent.run(AgentRequest("帮我做一下健康风险筛查", user_id="risk_user"))
        self.assertIn("偏高血压", result.answer)

    def test_model_configuration_was_migrated_without_exposing_value(self):
        settings = load_settings(self.db)
        self.assertTrue(settings.model_api_base)
        self.assertTrue(settings.model_api_key)
        self.assertTrue(settings.model_name)

    def test_general_chat_routes_to_configured_text_model_boundary(self):
        model = FakeTextModel()
        settings = Settings(database_path=self.db)
        repository = HealthRepository(self.db)
        agent = CareAgent(
            settings,
            repository,
            create_health_tool_registry(),
            model,
        )
        try:
            result = agent.run(AgentRequest("你好，请介绍一下自己", user_id="model_user"))
            self.assertEqual(result.answer, "模拟模型文本回答")
            self.assertEqual(model.calls, 1)
            self.assertIn("不诊断", model.last_system)
            self.assertIn("不得混称数据来源", model.last_system)
            self.assertIn("不得建议用户自行", model.last_system)
            self.assertIn("温和、尊重", model.last_system)
            self.assertIn("不得用温馨措辞弱化急症处置", model.last_system)
            self.assertIn("未命中固定危险关键词不等于已经排除风险", model.last_system)
            self.assertIn("不得自行新增工具证据中不存在的具体医疗阈值", model.last_system)
            self.assertIn("不是客服、数据库播报器", model.last_system)
            self.assertIn("适合语音播放的短句", model.last_system)
        finally:
            agent.close()

    def test_voice_mode_requests_spoken_style_and_tool_replies_are_conversational(self):
        model = FakeTextModel()
        settings = Settings(database_path=self.db)
        repository = HealthRepository(self.db)
        agent = CareAgent(
            settings,
            repository,
            create_health_tool_registry(),
            model,
            skill_model=NullTextModel(),
        )
        try:
            chat = agent.run(AgentRequest("今天心里有点闷，想和你说说话", user_id="voice_user", source="voice"))
            self.assertEqual(chat.answer, "模拟模型文本回答")
            self.assertIn("当前交互将用于语音播报", model.last_user)

            recorded = agent.run(AgentRequest("记录血压142/91", user_id="voice_user", source="voice"))
            self.assertIn("我已经帮您记下了", recorded.answer)
            self.assertNotIn("后续可询问", recorded.answer)

            worried = agent.run(AgentRequest("血压146/92，帮我记一下，我有点担心", user_id="voice_user", source="voice"))
            self.assertIn("听得出来", worried.answer)
            self.assertIn("有些担心", worried.answer)
            self.assertIn("146/92", worried.answer)

            reminder = agent.run(AgentRequest("明早7点提醒我测血压", user_id="voice_user", source="voice"))
            self.assertIn("已经安排好了", reminder.answer)
            self.assertIn("还没有连接语音播放设备", reminder.answer)
            self.assertNotIn("当前原型", reminder.answer)
            self.assertNotIn("部署端调度器", reminder.answer)

            page_reminder = agent.run(
                AgentRequest("明早7点提醒我测血压", user_id="page_user", source="dashboard")
            )
            self.assertIn("会在这个页面提醒您", page_reminder.answer)
            self.assertIn("还没有连接语音播放设备", page_reminder.answer)
        finally:
            agent.close()

    def test_previous_dialogue_is_sent_to_text_model(self):
        model = FakeTextModel()
        settings = Settings(database_path=self.db)
        repository = HealthRepository(self.db)
        agent = CareAgent(settings, repository, create_health_tool_registry(), model)
        try:
            first = agent.run(AgentRequest("本轮代号是青松", user_id="memory_user"))
            agent.run(AgentRequest("刚才的代号是什么", user_id="memory_user", session_id=first.session_id))
            self.assertIn("本轮代号是青松", model.last_user)
            self.assertIn("模拟模型文本回答", model.last_user)
        finally:
            agent.close()

    def test_durable_preference_drops_embedded_reply_instruction(self):
        model = FakeTextModel()
        settings = Settings(database_path=self.db)
        repository = HealthRepository(self.db)
        agent = CareAgent(settings, repository, create_health_tool_registry(), model)
        try:
            agent.run(AgentRequest("我喜欢你叫我王奶奶。只回复：早上好，王奶奶。", user_id="safe_memory"))
            agent.run(AgentRequest("新的会话里请给我防跌倒建议", user_id="safe_memory"))
            self.assertIn("用户偏好称呼：王奶奶", model.last_user)
            self.assertNotIn("只回复：早上好", model.last_user)
        finally:
            agent.close()

    def test_contextual_health_synthesis_routes_to_model_with_structured_memory(self):
        model = FakeTextModel()
        settings = Settings(database_path=self.db)
        repository = HealthRepository(self.db)
        agent = CareAgent(settings, repository, create_health_tool_registry(), model)
        try:
            seed = agent.run(AgentRequest("记录血压 145/92，空腹血糖 7.3", user_id="grounded_user"))
            result = agent.run(
                AgentRequest(
                    "请基于已经保存的信息，列出血压和空腹血糖数值。",
                    user_id="grounded_user",
                    session_id=seed.session_id,
                )
            )
            self.assertEqual(result.intent, Intent.GENERAL_CHAT)
            self.assertEqual(result.answer, "模拟模型文本回答")
            self.assertIn("blood_pressure=145", model.last_user)
            self.assertIn("blood_glucose=7.3", model.last_user)
            self.assertIn("由新到旧排列", model.last_user)
        finally:
            agent.close()

    def test_contextual_health_summary_survives_model_outage(self):
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), NullTextModel())
        try:
            first = agent.run(AgentRequest("记录血压 145/92，空腹血糖 7.3", user_id="offline_summary"))
            agent.run(AgentRequest("我有高血压", user_id="offline_summary", session_id=first.session_id))
            agent.run(AgentRequest("我现在吃氨氯地平，每天一片", user_id="offline_summary", session_id=first.session_id))
            result = agent.run(
                AgentRequest(
                    "请基于已经保存的信息概括健康情况并标明来源。",
                    user_id="offline_summary",
                    session_id=first.session_id,
                )
            )
            self.assertIn("健康档案", result.answer)
            self.assertIn("高血压", result.answer)
            self.assertIn("用药记录", result.answer)
            self.assertIn("氨氯地平", result.answer)
            self.assertIn("指标记录", result.answer)
            self.assertIn("145/92", result.answer)
            self.assertIn("7.3", result.answer)
        finally:
            agent.close()

    def test_unsafe_mild_symptom_model_output_is_replaced_by_warm_safe_template(self):
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), UnsafeSymptomModel())
        try:
            first = agent.run(AgentRequest("我喜欢你叫我王奶奶", user_id="guard_user"))
            result = agent.run(
                AgentRequest(
                    "我在地毯边绊了一下，没有撞头，现在没有明显不舒服。",
                    user_id="guard_user",
                    session_id=first.session_id,
                )
            )
            self.assertIn("王奶奶", result.answer)
            self.assertIn("疼痛或肿胀", result.answer)
            self.assertNotIn("一两个小时", result.answer)
            self.assertNotIn("160/100", result.answer)
            self.assertNotIn("不算紧急", result.answer)
        finally:
            agent.close()

    def test_ungrounded_weather_and_false_storage_claim_are_not_used_as_warmth(self):
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), UngroundedGreetingModel())
        try:
            result = agent.run(AgentRequest("我喜欢你叫我王奶奶，请向我问好", user_id="grounded_warmth"))
            self.assertIn("王奶奶", result.answer)
            self.assertIn("我在这儿", result.answer)
            self.assertNotIn("天气不错", result.answer)
            self.assertNotIn("已经帮您", result.answer)
        finally:
            agent.close()

    def test_model_cannot_promise_uncreated_future_followup(self):
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), FalseFollowupPromiseModel())
        try:
            result = agent.run(AgentRequest("地毯边怎么处理比较安全？", user_id="promise_guard"))
            self.assertIn("固定好", result.answer)
            self.assertNotIn("我帮您记着", result.answer)
            self.assertNotIn("改天再问问", result.answer)
        finally:
            agent.close()

    def test_loneliness_reply_includes_social_connection_without_forced_medicalization(self):
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), LonelyActivityOnlyModel())
        try:
            result = agent.run(AgentRequest("孩子上班，我一个人在家有点孤单", user_id="lonely_user"))
            self.assertTrue(any(marker in result.answer for marker in ("家人", "朋友", "邻居", "电话")))
            self.assertNotIn("对血压也有好处", result.answer)
            self.assertIn("散散步", result.answer)
        finally:
            agent.close()

    def test_grounded_tool_response_is_polished_into_natural_spoken_chinese(self):
        model = GroundedMetricPolishModel()
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), model)
        try:
            seed = agent.run(
                AgentRequest(
                    "记录血压146/92",
                    user_id="polish_user",
                    metadata={"polish_tool_response": False},
                )
            )
            result = agent.run(
                AgentRequest("最近血压趋势怎么样", user_id="polish_user", session_id=seed.session_id, source="voice")
            )
            self.assertEqual(
                result.answer,
                "我查到了，最近一次血压是高压146、低压92。现在只有这一条记录，还看不出是升了还是降了。等您下次测完告诉我，我们再一起看看。",
            )
            self.assertIn("verified_fact_draft", model.last_system)
            self.assertIn("146/92", model.last_user)
            self.assertEqual(model.calls, 1)
        finally:
            agent.close()

    def test_tampered_tool_polish_falls_back_to_verified_draft(self):
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), TamperedMetricPolishModel())
        try:
            seed = agent.run(
                AgentRequest(
                    "记录血压146/92",
                    user_id="tamper_user",
                    metadata={"polish_tool_response": False},
                )
            )
            result = agent.run(AgentRequest("最近血压趋势怎么样", user_id="tamper_user", session_id=seed.session_id))
            self.assertIn("146/92", result.answer)
            self.assertNotIn("160/100", result.answer)
            self.assertNotIn("肯定没事", result.answer)
        finally:
            agent.close()

    def test_duplicate_numeric_verbalization_falls_back(self):
        repository = HealthRepository(self.db)
        agent = CareAgent(Settings(database_path=self.db), repository, create_health_tool_registry(), DuplicateMetricPolishModel())
        try:
            result = agent.run(AgentRequest("记录血压146/92", user_id="duplicate_polish", source="voice"))
            self.assertEqual(result.answer.count("146"), 1)
            self.assertEqual(result.answer.count("92"), 1)
            self.assertIn("记下", result.answer)
        finally:
            agent.close()


if __name__ == "__main__":
    unittest.main()
