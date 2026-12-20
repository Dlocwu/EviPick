import tempfile
import unittest
from pathlib import Path

from evipick_agent.runtime.dotenv_loader import load_dotenv


class DotenvTests(unittest.TestCase):
    def test_last_duplicate_value_wins_inside_dotenv(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "EVIPICK_COMMERCE_SOURCE=\nEVIPICK_COMMERCE_SOURCE=ebay\n",
                encoding="utf-8",
            )
            environ = {}
            self.assertTrue(load_dotenv(path, environ))
            self.assertEqual(environ["EVIPICK_COMMERCE_SOURCE"], "ebay")

    def test_loads_values_and_preserves_existing_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "# comment\nFIRST=value\nexport SECOND=two\nQUOTED=\"hello world\"\n",
                encoding="utf-8",
            )
            env = {"FIRST": "existing"}
            self.assertTrue(load_dotenv(path, env))
            self.assertEqual(env["FIRST"], "existing")
            self.assertEqual(env["SECOND"], "two")
            self.assertEqual(env["QUOTED"], "hello world")

    def test_missing_file_is_not_an_error(self):
        self.assertFalse(load_dotenv(Path("/tmp/evipick-missing-dotenv"), {}))

    def test_rejects_invalid_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("not-an-assignment\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "line 1"):
                load_dotenv(path, {})


if __name__ == "__main__":
    unittest.main()
