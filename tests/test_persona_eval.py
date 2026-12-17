import asyncio
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name, relative_path):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PersonaEvaluationTests(unittest.TestCase):
    def test_persona_cases_all_pass(self):
        evaluate = _load_script("evipick_evaluate_script", "scripts/evaluate.py")
        cases = json.loads(
            (ROOT / "evaluations" / "persona_cases.json").read_text(encoding="utf-8")
        )
        report = asyncio.run(evaluate.evaluate(cases))
        failed = [row for row in report["results"] if not row["passed"]]
        self.assertEqual(failed, [])
        self.assertEqual(report["passed"], report["cases"])
        self.assertEqual(report["metrics"]["persona_flow_pass_rate"], 1.0)
        persona_metrics = report["persona_metrics"]
        self.assertEqual(persona_metrics["selection_rate"], 0.7143)
        self.assertEqual(persona_metrics["decision_completion_rate"], 1.0)
        self.assertEqual(persona_metrics["trust_rating_avg"], 4.5)

    def test_metrics_report_handles_missing_db(self):
        report_script = _load_script(
            "evipick_persona_metrics_report", "scripts/persona_metrics_report.py"
        )
        report = report_script.build_report(str(ROOT / "does-not-exist.sqlite3"))
        self.assertFalse(report["exists"])
        self.assertIsNone(report["summary"]["selection_rate"])

    def test_metrics_report_reads_existing_db(self):
        import tempfile

        from evipick_agent.persona_metrics import PersonaMetricsStore

        report_script = _load_script(
            "evipick_persona_metrics_report_existing", "scripts/persona_metrics_report.py"
        )
        with tempfile.TemporaryDirectory() as temp:
            db_path = str(Path(temp) / "metrics.sqlite3")
            store = PersonaMetricsStore(db_path)
            store.record("persona_cards_shown", "s1", meta={"count": 5})
            store.record("persona_selected", "s1", "dami")
            store.close()
            report = report_script.build_report(db_path)
        self.assertTrue(report["exists"])
        self.assertEqual(report["summary"]["selection_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
