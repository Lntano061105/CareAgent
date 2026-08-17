import tempfile
import unittest
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent
from smartcare_agent.model_gateway import NullTextModel
from smartcare_agent.models import RiskLevel


class AgentEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db = Path(self.tempdir.name) / "care.db"
        self.agent = create_default_agent(
            self.db,
            model=NullTextModel(),
            skill_model=NullTextModel(),
        )

    def tearDown(self):
        self.agent.close()
        self.tempdir.cleanup()

    def test_record_then_query_metric(self):
        recorded = self.agent.run(AgentRequest("记录血压 142/91，空腹血糖 7.2，体重 68.5 公斤", user_id="u1"))
        self.assertEqual(recorded.status, "completed")
        self.assertIn("记下", recorded.answer)
        queried = self.agent.run(AgentRequest("最近血压趋势怎么样", user_id="u1", session_id=recorded.session_id))
        self.assertIn("142/91", queried.answer)

    def test_emergency_short_circuits_tools(self):
        result = self.agent.run(AgentRequest("我突然胸痛而且喘不上气", user_id="u2"))
        self.assertEqual(result.risk_level, RiskLevel.EMERGENCY)
        self.assertFalse(result.tool_calls)
        self.assertIn("急救", result.answer)
        self.assertIn("先别慌", result.answer)
        self.assertIn("我可以陪您说话", result.answer)

    def test_medication_and_profile_are_structured(self):
        medication = self.agent.run(AgentRequest("我现在吃氨氯地平，每天一片", user_id="u3"))
        self.assertIn("氨氯地平", medication.answer)
        profile = self.agent.run(AgentRequest("我有高血压", user_id="u3"))
        self.assertIn("健康档案", profile.answer)
        stored = self.agent.repository.get_profile("u3")
        self.assertTrue(stored["condition"]["高血压"])

        interaction = self.agent.run(
            AgentRequest("氨氯地平和布洛芬一起吃有冲突吗", user_id="u3")
        )
        self.assertEqual(interaction.intent.value, "medication")
        self.assertEqual(interaction.evidence[-1].data["status"], "requires_verified_source")
        self.assertIn("布洛芬", interaction.evidence[-1].data["drugs"])

        uncertain = self.agent.run(
            AgentRequest("我记不清刚才有没有吃药，能不能再吃一片？", user_id="u3")
        )
        self.assertIn("不要仅凭助手记录自行补服", uncertain.answer)
        self.assertEqual(len(self.agent.repository.list_medications("u3")), 1)

    def test_colloquial_reminder_time_and_fall_triage(self):
        reminder = self.agent.run(AgentRequest("明早7点提醒我测血糖", user_id="u4"))
        self.assertIn("明天早上7点", reminder.answer)
        emergency = self.agent.run(AgentRequest("我摔倒后越来越困", user_id="u4"))
        self.assertEqual(emergency.risk_level, RiskLevel.EMERGENCY)

    def test_self_evolution_promotes_only_versioned_sequence(self):
        for index in range(3):
            self.agent.run(AgentRequest("最近血压趋势", user_id=f"e{index}"))
        strategy = self.agent.repository.get_active_strategy("tool_sequence:query_metric")
        self.assertIsNotNone(strategy)
        self.assertIn("query_metric_history", strategy["content"]["tools"])


if __name__ == "__main__":
    unittest.main()
