import tempfile
import unittest
from pathlib import Path

from evipick_agent.core.agent_contract import agent_system_prompt, load_agent_instructions


class PromptingTests(unittest.TestCase):
    def test_project_agent_document_is_loaded(self):
        instructions = load_agent_instructions()
        self.assertIn("EviPick", instructions)
        self.assertIn("普通对话", instructions)
        self.assertIn("eBay", instructions)

    def test_role_prompt_contains_shared_contract(self):
        prompt = agent_system_prompt("当前角色只返回 JSON。", "共享契约内容")
        self.assertIn("共享契约内容", prompt)
        self.assertIn("当前角色只返回 JSON", prompt)

    def test_missing_document_degrades_without_crashing(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "missing.md")
            self.assertEqual(load_agent_instructions(missing), "")


if __name__ == "__main__":
    unittest.main()
