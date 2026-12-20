from __future__ import annotations

import json
from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    List,
    Optional,
)

from ..core.prompts import MEMORY_EXTRACTOR_PROMPT
from .schemas import LLMMessage
from .providers import BaseLLMProvider


MEMORY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "memories": {
            "type": "array",
            "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {
                    "memory_type": {
                        "type": "string",
                        "enum": [
                            "explicit_preference",
                            "explicit_exclusion",
                            "budget_preference",
                            "platform_preference",
                        ],
                    },
                    "category": {"type": ["string", "null"]},
                    "attribute_name": {"type": ["string", "null"]},
                    "content": {"type": "string", "minLength": 1},
                    "value": {"type": ["string", "null"]},
                    "polarity": {
                        "type": "string",
                        "enum": ["positive", "negative", "neutral"],
                    },
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": [
                    "memory_type",
                    "category",
                    "attribute_name",
                    "content",
                    "value",
                    "polarity",
                    "confidence",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["memories"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ExtractedMemory:
    memory_type: str
    category: Optional[str]
    attribute_name: Optional[str]
    content: str
    value: Optional[str]
    polarity: str
    confidence: float


class LLMMemoryExtractor:
    """仅从一轮用户消息中抽取明确且长期有效的购物偏好。"""

    def __init__(self, provider: BaseLLMProvider, agent_instructions: str = "") -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions

    async def extract(
        self,
        user_text: str,
        goal: Optional[Dict[str, Any]] = None,
    ) -> List[ExtractedMemory]:
        payload = {
            "user_message": user_text,
            "current_goal": goal or {},
        }
        data = await self.provider.complete_json(
            [
                LLMMessage(
                    "system",
                    MEMORY_EXTRACTOR_PROMPT.render(self.agent_instructions),
                ),
                LLMMessage(
                    "user",
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ),
            ],
            MEMORY_SCHEMA,
            max_tokens=800,
            temperature=0,
        )
        raw_items = data.get("memories", [])
        if not isinstance(raw_items, list):
            return []
        result: List[ExtractedMemory] = []
        for item in raw_items[:5]:
            if not isinstance(item, dict):
                continue
            content = _optional_string(item.get("content"))
            memory_type = _optional_string(item.get("memory_type"))
            confidence = _confidence(item.get("confidence"))
            if not content or memory_type not in {
                "explicit_preference",
                "explicit_exclusion",
                "budget_preference",
                "platform_preference",
            } or confidence < 0.75:
                continue
            polarity = _optional_string(item.get("polarity")) or "neutral"
            if polarity not in {"positive", "negative", "neutral"}:
                polarity = "neutral"
            result.append(
                ExtractedMemory(
                    memory_type=memory_type,
                    category=_optional_string(item.get("category")),
                    attribute_name=_optional_string(item.get("attribute_name")),
                    content=content[:500],
                    value=_optional_string(item.get("value")),
                    polarity=polarity,
                    confidence=confidence,
                )
            )
        return result


def _optional_string(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _confidence(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return min(max(float(value), 0.0), 1.0)
    return 0.0
