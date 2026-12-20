from __future__ import annotations

from typing import (
    Any,
    Dict,
    Optional,
    Protocol,
)


class SessionRepository(Protocol):
    """序列化 ConversationSession 记录的持久化边界。"""

    def initialize(self) -> None:
        ...

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        ...

    def save(self, record: Dict[str, Any]) -> None:
        ...

    def delete(self, session_id: str) -> bool:
        ...
