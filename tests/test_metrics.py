import unittest

from smartcare_agent.metrics import MetricPipeline


class MetricPipelineTests(unittest.TestCase):
    def setUp(self):
        self.pipeline = MetricPipeline()

    def test_extracts_and_normalizes_multiple_metrics(self):
        result = self.pipeline.extract("今天血压 142/91，空腹血糖 126 mg/dL，体重 136 斤", user_id="u1")
        self.assertFalse(result.issues)
        values = {item.metric_type: item for item in result.measurements}
        self.assertEqual(values["blood_pressure"].secondary_value, 91)
        self.assertAlmostEqual(values["blood_glucose"].primary_value, 7.0)
        self.assertEqual(values["blood_glucose"].context, "fasting")
        self.assertEqual(values["weight"].primary_value, 68.0)

    def test_rejects_implausible_pressure(self):
        result = self.pipeline.extract("血压 40/180")
        self.assertTrue(result.issues)
        self.assertFalse(result.measurements)


if __name__ == "__main__":
    unittest.main()
