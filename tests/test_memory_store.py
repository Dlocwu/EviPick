import unittest

from evipick_agent.runtime.memory import LongTermMemoryStore, MemoryRecord
from evipick_agent.vector.qdrant import QdrantVectorStore


class FakeMemoryRepository:
    def __init__(self):
        self.items = {}

    def initialize(self):
        pass

    def upsert(self, memory):
        self.items[memory.memory_id] = memory

    def get_many(self, user_id, memory_ids):
        return [
            self.items[memory_id]
            for memory_id in memory_ids
            if memory_id in self.items and self.items[memory_id].user_id == user_id
        ]

    def list_relevant(self, user_id, category=None, limit=20):
        return []

    def set_status(self, user_id, memory_id, status):
        memory = self.items.get(memory_id)
        if memory is None or memory.user_id != user_id:
            return False
        memory.status = status
        return True


class FakeVectorStore:
    def __init__(self):
        self.ids = []
        self.deleted = []

    def ensure_collection(self):
        pass

    def upsert(self, memory, vector):
        self.ids.insert(0, memory.memory_id)

    def search(self, user_id, vector, category=None, limit=10):
        return self.ids[:limit]

    def delete(self, user_id, memory_id):
        self.deleted.append((user_id, memory_id))


class MemoryStoreTests(unittest.TestCase):
    def test_mysql_authority_filters_cross_user_vector_hits(self):
        repository = FakeMemoryRepository()
        vectors = FakeVectorStore()
        store = LongTermMemoryStore(repository, vectors)
        own = MemoryRecord("user-a", "explicit_preference", "不喜欢曲面屏")
        other = MemoryRecord("user-b", "explicit_preference", "喜欢曲面屏")
        store.remember(own, [1.0, 0.0])
        store.remember(other, [0.0, 1.0])

        recalled = store.recall("user-a", [1.0, 0.0])
        self.assertEqual([item.memory_id for item in recalled], [own.memory_id])

    def test_qdrant_search_always_filters_user_and_status(self):
        calls = []

        def transport(method, url, headers, payload, timeout):
            calls.append((method, url, payload))
            if url.endswith("/points/search"):
                return {
                    "result": [
                        {
                            "id": "point-1",
                            "payload": {"memory_id": "memory-1"},
                        }
                    ]
                }
            return {"result": True}

        store = QdrantVectorStore(
            "http://127.0.0.1:6333",
            "evipick_memories",
            2,
            transport=transport,
        )
        result = store.search("user-a", [0.1, 0.9], category="电脑")
        self.assertEqual(result, ["memory-1"])
        must = calls[-1][2]["filter"]["must"]
        self.assertIn({"key": "user_id", "match": {"value": "user-a"}}, must)
        self.assertIn({"key": "status", "match": {"value": "active"}}, must)
        self.assertIn({"key": "category", "match": {"value": "电脑"}}, must)

    def test_qdrant_rejects_wrong_embedding_dimension(self):
        store = QdrantVectorStore(
            "http://127.0.0.1:6333",
            "evipick_memories",
            3,
            transport=lambda *args: {"result": True},
        )
        with self.assertRaisesRegex(ValueError, "dimension mismatch"):
            store.search("user-a", [1.0, 2.0])

    def test_forget_is_user_scoped_and_removes_vector(self):
        repository = FakeMemoryRepository()
        vectors = FakeVectorStore()
        store = LongTermMemoryStore(repository, vectors)
        memory = MemoryRecord("user-a", "explicit_preference", "不喜欢曲面屏")
        store.remember(memory, [1.0, 0.0])

        self.assertFalse(store.forget("user-b", memory.memory_id))
        self.assertTrue(store.forget("user-a", memory.memory_id))
        self.assertEqual(memory.status, "deleted")
        self.assertEqual(vectors.deleted, [("user-a", memory.memory_id)])


if __name__ == "__main__":
    unittest.main()
