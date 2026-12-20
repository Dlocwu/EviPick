from __future__ import annotations

import json
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
)
from urllib.request import Request, urlopen

from ..runtime.memory import MemoryRecord


Transport = Callable[[str, str, Dict[str, str], Optional[Dict[str, Any]], float], Dict[str, Any]]


class QdrantVectorStore:
    def __init__(
        self,
        base_url: str,
        collection: str,
        vector_size: int,
        api_key: str = "",
        timeout_seconds: float = 15.0,
        transport: Optional[Transport] = None,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("Qdrant URL must use HTTP or HTTPS")
        if not collection or not collection.replace("_", "").replace("-", "").isalnum():
            raise ValueError("invalid Qdrant collection name")
        if vector_size <= 0:
            raise ValueError("vector_size must be positive")
        self.base_url = base_url.rstrip("/")
        self.collection = collection
        self.vector_size = int(vector_size)
        self.api_key = api_key
        self.timeout_seconds = float(timeout_seconds)
        self.transport = transport or _request_json

    def ensure_collection(self) -> None:
        self._request(
            "PUT",
            "/collections/%s" % self.collection,
            {"vectors": {"size": self.vector_size, "distance": "Cosine"}},
        )

    def upsert(self, memory: MemoryRecord, vector: Sequence[float]) -> None:
        values = _vector(vector, self.vector_size)
        self._request(
            "PUT",
            "/collections/%s/points?wait=true" % self.collection,
            {
                "points": [
                    {
                        "id": memory.memory_id,
                        "vector": values,
                        "payload": {
                            "memory_id": memory.memory_id,
                            "user_id": memory.user_id,
                            "category": memory.category,
                            "memory_type": memory.memory_type,
                            "status": memory.status,
                        },
                    }
                ]
            },
        )

    def search(
        self,
        user_id: str,
        vector: Sequence[float],
        category: Optional[str] = None,
        limit: int = 10,
    ) -> List[str]:
        must = [
            {"key": "user_id", "match": {"value": user_id}},
            {"key": "status", "match": {"value": "active"}},
        ]
        if category:
            must.append({"key": "category", "match": {"value": category}})
        result = self._request(
            "POST",
            "/collections/%s/points/search" % self.collection,
            {
                "vector": _vector(vector, self.vector_size),
                "filter": {"must": must},
                "limit": max(1, min(int(limit), 50)),
                "with_payload": True,
                "with_vector": False,
            },
        ).get("result", [])
        return [
            str(item.get("payload", {}).get("memory_id") or item.get("id"))
            for item in result
            if isinstance(item, dict)
            and (item.get("payload", {}).get("memory_id") or item.get("id"))
        ]

    def delete(self, user_id: str, memory_id: str) -> None:
        # 同时限定用户和记忆 ID，避免调用方即使取得其他用户的记忆 ID，
        # 也能跨用户删除数据。
        self._request(
            "POST",
            "/collections/%s/points/delete?wait=true" % self.collection,
            {
                "filter": {
                    "must": [
                        {"key": "user_id", "match": {"value": user_id}},
                        {"key": "memory_id", "match": {"value": memory_id}},
                    ]
                }
            },
        )

    def _request(self, method: str, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["api-key"] = self.api_key
        return self.transport(
            method,
            self.base_url + path,
            headers,
            payload,
            self.timeout_seconds,
        )


def _vector(value: Sequence[float], expected_size: int) -> List[float]:
    result = [float(item) for item in value]
    if len(result) != expected_size:
        raise ValueError("embedding dimension mismatch: expected %d" % expected_size)
    return result


def _request_json(
    method: str,
    url: str,
    headers: Dict[str, str],
    payload: Optional[Dict[str, Any]],
    timeout_seconds: float,
) -> Dict[str, Any]:
    body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers=headers, method=method)
    with urlopen(request, timeout=timeout_seconds) as response:
        value = json.loads(response.read().decode("utf-8") or "{}")
    if not isinstance(value, dict):
        raise ValueError("Qdrant returned a non-object response")
    return value
