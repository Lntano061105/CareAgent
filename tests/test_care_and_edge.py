import tempfile
import unittest
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent
from smartcare_agent.edge import KeywordSpotter, MockKwsBackend
from smartcare_agent.model_gateway import NullTextModel


class CareAndEdgeTests(unittest.TestCase):
    def test_proactive_care_respects_cooldown(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = create_default_agent(
                Path(directory) / "care.db",
                model=NullTextModel(),
                skill_model=NullTextModel(),
            )
            try:
                agent.run(AgentRequest("血压 150/95", user_id="u1"))
                self.assertIsNotNone(agent.check_proactive_care("u1"))
                self.assertIsNone(agent.check_proactive_care("u1"))
            finally:
                agent.close()

    def test_keyword_spotter_debounce(self):
        spotter = KeywordSpotter(MockKwsBackend(), required_hits=2)
        self.assertIsNone(spotter.process([0.0]))
        self.assertEqual(spotter.process([0.0]), "smartcare")


if __name__ == "__main__":
    unittest.main()
