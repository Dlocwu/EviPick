import copy
import unittest
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor

from evipick_agent.agent import EviPickAgent
from evipick_agent.conversation import (
    ConversationManager,
    SessionAccessDeniedError,
)
from evipick_agent.tools import build_mock_registry


class InMemorySessionRepository:
    def __init__(self):
        self.records = {}

    def initialize(self):
        pass

    def load(self, session_id):
        value = self.records.get(session_id)
        return copy.deepcopy(value) if value else None

    def save(self, record):
        self.records[record["session_id"]] = copy.deepcopy(record)

    def delete(self, session_id):
        return self.records.pop(session_id, None) is not None


class PersistentSessionTests(unittest.IsolatedAsyncioTestCase):
    def test_restoring_old_laptop_session_discards_unrelated_saved_candidates(self):
        repository = InMemorySessionRepository()
        manager = ConversationManager(EviPickAgent(build_mock_registry()), repository=repository)
        session = manager.create_session()
        record = repository.records[session.session_id]
        record["context"].update({
            "category": "轻薄本", "keyword": "轻薄本", "search_query": "轻薄本",
            "last_recommendations": [
                {"sku_id": "phone", "title": "iPhone 16"},
                {"sku_id": "laptop", "title": "ThinkPad X1 laptop"},
                {"sku_id": "headphones", "title": "Sony Headphones"},
            ],
        })
        restarted = ConversationManager(EviPickAgent(build_mock_registry()), repository=repository)
        restored = restarted.get_session(session.session_id)
        self.assertEqual([item["sku_id"] for item in restored.last_recommendations], ["laptop"])
    def test_concurrent_reload_shares_session_and_lock(self):
        repository = InMemorySessionRepository()
        first_manager = ConversationManager(EviPickAgent(build_mock_registry()), repository=repository)
        session = first_manager.create_session()
        manager = ConversationManager(EviPickAgent(build_mock_registry()), repository=repository)
        barrier = threading.Barrier(2)
        load = repository.load

        def concurrent_load(session_id):
            record = load(session_id)
            barrier.wait(timeout=2)
            return record

        repository.load = concurrent_load
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(manager.get_session, session.session_id)
            second = pool.submit(manager.get_session, session.session_id)
            self.assertIs(first.result(timeout=2), second.result(timeout=2))

    async def test_session_can_be_reloaded_after_manager_restart(self):
        repository = InMemorySessionRepository()
        user_id = str(uuid.uuid4())
        first_manager = ConversationManager(
            EviPickAgent(build_mock_registry()), repository=repository
        )
        first = await first_manager.chat(
            "预算1000，推荐降噪蓝牙耳机", user_id=user_id
        )

        second_manager = ConversationManager(
            EviPickAgent(build_mock_registry()), repository=repository
        )
        restored = second_manager.get_session(first.session_id, user_id=user_id)
        self.assertEqual(restored.user_id, user_id)
        self.assertEqual(restored.category, "降噪蓝牙耳机")
        self.assertEqual(restored.keyword, "降噪蓝牙耳机")
        self.assertTrue(restored.last_recommendations)
        self.assertEqual(restored.last_recommendations[0]["rank"], 1)
        self.assertEqual(restored.turns[-1].turn_id, 1)

    async def test_session_is_isolated_by_user_id(self):
        repository = InMemorySessionRepository()
        owner = str(uuid.uuid4())
        manager = ConversationManager(
            EviPickAgent(build_mock_registry()), repository=repository
        )
        result = await manager.chat("推荐机械键盘", user_id=owner)
        with self.assertRaises(SessionAccessDeniedError):
            manager.get_session(result.session_id, user_id=str(uuid.uuid4()))


if __name__ == "__main__":
    unittest.main()
