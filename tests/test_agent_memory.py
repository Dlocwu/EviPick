import json
import unittest

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.llm.planner import LLMPlanner
from evipick_agent.runtime.memory import MemoryRecord
from evipick_agent.core.models import (
    AgentResponse,
    Goal,
    Intent,
)
from evipick_agent.core.registry import ToolRegistry
from evipick_agent.tools import build_mock_registry


class FakeMemoryRepository:
    def __init__(self, records=None):
        self.records = {item.memory_id: item for item in (records or [])}

    def initialize(self):
        pass

    def upsert(self, memory):
        self.records[memory.memory_id] = memory

    def get_many(self, user_id, memory_ids):
        return [
            self.records[memory_id]
            for memory_id in memory_ids
            if memory_id in self.records
            and self.records[memory_id].user_id == user_id
        ]

    def list_relevant(self, user_id, category=None, limit=20):
        return [
            item
            for item in self.records.values()
            if item.user_id == user_id
            and item.status == "active"
            and (category is None or item.category in {None, category})
        ][:limit]

    def set_status(self, user_id, memory_id, status):
        item = self.records.get(memory_id)
        if item is None or item.user_id != user_id:
            return False
        item.status = status
        return True


class MemoryExtractionProvider:
    provider_name = "test"
    model = "memory-extractor"

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        del messages, max_tokens, temperature
        if "memories" not in schema.get("properties", {}):
            raise AssertionError("unexpected LLM role")
        return {
            "memories": [
                {
                    "memory_type": "explicit_exclusion",
                    "category": "手机",
                    "attribute_name": "screen_shape",
                    "content": "不喜欢曲面屏",
                    "value": "曲面屏",
                    "polarity": "negative",
                    "confidence": 0.98,
                }
            ]
        }


class AgentMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_recalled_memory_is_added_to_agent_evidence(self):
        memory = MemoryRecord(
            user_id="user-a",
            memory_type="explicit_exclusion",
            content="不喜欢曲面屏",
            category="手机",
            attribute_name="screen_shape",
            structured_value={"value": "曲面屏"},
            polarity="negative",
        )
        repository = FakeMemoryRepository([memory])
        agent = EviPickAgent(build_mock_registry(), memory_repository=repository)

        result = await agent.run(
            "预算5000元，推荐手机",
            conversation_context={"user_id": "user-a"},
        )

        self.assertEqual(result.trace["memory"]["recall"]["recalled"], 1)
        self.assertIn("memory_context", result.trace["evidence"]["steps"])

    async def test_explicit_preference_is_written_with_stable_id(self):
        repository = FakeMemoryRepository()
        agent = EviPickAgent(
            ToolRegistry(),
            llm_provider=MemoryExtractionProvider(),
            memory_repository=repository,
        )
        response = AgentResponse(
            run_id="run-1",
            intent=Intent.PRODUCT_RECOMMEND,
            answer="好的。",
            verified=True,
            issues=[],
            trace={"goal": {"category": "手机"}},
        )

        first = await agent.remember_turn(
            "user-a", "session-a", 1, "我一直不喜欢曲面屏", response
        )
        second = await agent.remember_turn(
            "user-a", "session-b", 2, "我一直不喜欢曲面屏", response
        )

        self.assertEqual(first["stored"], 1)
        self.assertEqual(second["stored"], 1)
        self.assertEqual(first["memory_ids"], second["memory_ids"])
        self.assertEqual(len(repository.records), 1)
        stored = next(iter(repository.records.values()))
        self.assertEqual(stored.source_session_id, "session-b")
        self.assertEqual(stored.source_turn_id, 2)

    def test_planner_prompt_receives_memory_as_bounded_context(self):
        planner = LLMPlanner(MemoryExtractionProvider())
        messages = planner._messages(
            Goal("推荐手机", Intent.PRODUCT_RECOMMEND, category="手机"),
            ToolRegistry(),
            [],
            None,
            [],
            None,
            False,
            [],
            None,
            [
                {
                    "memory_id": "memory-1",
                    "memory_type": "explicit_exclusion",
                    "content": "不喜欢曲面屏",
                }
            ],
        )

        payload = json.loads(messages[-1].content)
        self.assertEqual(
            payload["workflow_context"]["user_memories"][0]["memory_id"],
            "memory-1",
        )


if __name__ == "__main__":
    unittest.main()
