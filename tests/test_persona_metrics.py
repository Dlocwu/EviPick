import os
import tempfile
import unittest
from pathlib import Path

from evipick_agent.persona.metrics import PersonaMetricsStore, get_default_metrics_store


class PersonaMetricsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "metrics.sqlite")
        self.store = PersonaMetricsStore(self.path)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_summary_rates(self):
        self.store.record("persona_cards_shown", "s1", meta={"count": 5})
        self.store.record("persona_selected", "s1", "dami")
        self.store.record("persona_reselected", "s1", "dami")
        self.store.record("persona_recommendation_completed", "s1", "dami")
        self.store.record("persona_trust_rated", "s1", meta={"score": 4.5})
        self.store.record("persona_trust_rated", "s2", meta={"score": 3.5})

        summary = self.store.summary()
        self.assertEqual(summary["selection_rate"], 1.0)
        self.assertEqual(summary["decision_completion_rate"], 1.0)
        self.assertEqual(summary["persona_reselect_rate"], 1.0)
        self.assertEqual(summary["trust_rating_avg"], 4.0)

    def test_empty_summary_has_none_rates(self):
        summary = self.store.summary()
        self.assertIsNone(summary["selection_rate"])
        self.assertIsNone(summary["trust_rating_avg"])

    def test_rates_count_distinct_sessions(self):
        # 同一会话多次展示/切换只算一个用户，避免完成率超过 1
        self.store.record("persona_cards_shown", "s1", meta={"count": 5})
        self.store.record("persona_cards_shown", "s1", meta={"count": 5})
        self.store.record("persona_cards_shown", "s2", meta={"count": 5})
        self.store.record("persona_selected", "s1", "dami")
        self.store.record("persona_switched", "s1", "jike")
        self.store.record("persona_recommendation_completed", "s1", "dami")
        self.store.record("persona_recommendation_completed", "s1", "jike")

        summary = self.store.summary()
        self.assertEqual(summary["counts"]["persona_cards_shown"], 3)
        self.assertEqual(summary["selection_rate"], 0.5)
        self.assertEqual(summary["decision_completion_rate"], 1.0)
        self.assertEqual(summary["persona_reselect_rate"], 0.0)

    def test_env_empty_disables_metrics(self):
        original = os.environ.get("EVIPICK_METRICS_DB")
        os.environ["EVIPICK_METRICS_DB"] = ""
        try:
            self.assertIsNone(get_default_metrics_store())
        finally:
            if original is None:
                os.environ.pop("EVIPICK_METRICS_DB", None)
            else:
                os.environ["EVIPICK_METRICS_DB"] = original


if __name__ == "__main__":
    unittest.main()
