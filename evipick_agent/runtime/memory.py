from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Protocol,
    Sequence,
)


@dataclass
class MemoryRecord:
    user_id: str
    memory_type: str
    content: str
    category: Optional[str] = None
    attribute_name: Optional[str] = None
    structured_value: Dict[str, Any] = field(default_factory=dict)
    polarity: Optional[str] = None
    confidence: float = 1.0
    source_session_id: Optional[str] = None
    source_turn_id: Optional[int] = None
    status: str = "active"
    memory_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: str = field(
        default_factory=lambda: datetime.now().isoformat(timespec="seconds")
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now().isoformat(timespec="seconds")
    )
    expires_at: Optional[str] = None


class MemoryRepository(Protocol):
    def initialize(self) -> None:
        ...

    def upsert(self, memory: MemoryRecord) -> None:
        ...

    def get_many(self, user_id: str, memory_ids: Sequence[str]) -> List[MemoryRecord]:
        ...

    def list_relevant(
        self,
        user_id: str,
        category: Optional[str] = None,
        limit: int = 20,
    ) -> List[MemoryRecord]:
        ...

    def set_status(self, user_id: str, memory_id: str, status: str) -> bool:
        ...


class VectorStore(Protocol):
    def ensure_collection(self) -> None:
        ...

    def upsert(self, memory: MemoryRecord, vector: Sequence[float]) -> None:
        ...

    def search(
        self,
        user_id: str,
        vector: Sequence[float],
        category: Optional[str] = None,
        limit: int = 10,
    ) -> List[str]:
        ...

    def delete(self, user_id: str, memory_id: str) -> None:
        ...


class LongTermMemoryStore:
    """MySQL 是权威数据源；向量数据库只作为召回索引。"""

    def __init__(self, repository: MemoryRepository, vectors: VectorStore) -> None:
        self.repository = repository
        self.vectors = vectors

    def initialize(self) -> None:
        self.repository.initialize()
        self.vectors.ensure_collection()

    def remember(self, memory: MemoryRecord, vector: Sequence[float]) -> None:
        if not memory.user_id:
            raise ValueError("memory requires user_id")
        if not memory.content.strip():
            raise ValueError("memory content must not be empty")
        self.repository.upsert(memory)
        try:
            self.vectors.upsert(memory, vector)
        except Exception:
            # MySQL 始终是真实数据源；后续索引修复任务可以根据 MySQL 中的有效记忆
            # 安全重建 Qdrant。
            raise

    def recall(
        self,
        user_id: str,
        vector: Sequence[float],
        category: Optional[str] = None,
        limit: int = 10,
    ) -> List[MemoryRecord]:
        ids = self.vectors.search(user_id, vector, category=category, limit=limit)
        if not ids:
            return []
        records = self.repository.get_many(user_id, ids)
        by_id = {record.memory_id: record for record in records}
        # 保留语义排序结果，并再次执行用户隔离。
        return [
            by_id[memory_id]
            for memory_id in ids
            if memory_id in by_id
            and by_id[memory_id].user_id == user_id
            and by_id[memory_id].status == "active"
        ]

    def forget(self, user_id: str, memory_id: str) -> bool:
        """软删除源记录，并移除对应的向量索引条目。"""
        changed = self.repository.set_status(user_id, memory_id, "deleted")
        if changed:
            self.vectors.delete(user_id, memory_id)
        return changed
