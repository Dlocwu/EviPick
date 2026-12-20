from __future__ import annotations

from dataclasses import dataclass, replace
import json
from typing import (
    Any,
    Dict,
    Optional,
)

from ..core.models import Goal, Intent
from ..core.prompts import GOAL_ENRICHER_PROMPT
from .schemas import LLMMessage
from .providers import BaseLLMProvider


GOAL_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": [intent.value for intent in Intent],
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "category": {"type": ["string", "null"]},
        "keyword": {"type": ["string", "null"]},
        "budget_min_cents": {"type": ["integer", "null"], "minimum": 0},
        "budget_max_cents": {"type": ["integer", "null"], "minimum": 0},
        "features": {"type": "array", "items": {"type": "string"}},
        "platform": {
            "type": ["string", "null"],
            "enum": ["ebay", "zhihu", "all", None],
        },
        "search_query": {"type": ["string", "null"]},
        "currency": {"type": ["string", "null"]},
        "requirement_decision": {
            "type": "string",
            "enum": ["execute", "clarify", "not_applicable"],
        },
        "missing_dimension": {"type": ["string", "null"]},
        "clarification_question": {"type": ["string", "null"]},
        "decision_reason": {"type": "string"},
    },
    "required": [
        "intent",
        "confidence",
        "category",
        "keyword",
        "budget_min_cents",
        "budget_max_cents",
        "features",
        "platform",
        "search_query",
        "currency",
        "requirement_decision",
        "missing_dimension",
        "clarification_question",
        "decision_reason",
    ],
    "additionalProperties": False,
}

LLM_ROUTABLE_INTENTS = {
    Intent.PRODUCT_RECOMMEND,
    Intent.PRICE_COMPARE,
    Intent.TIMING_ADVICE,
    Intent.BUDGET_ALLOCATE,
    Intent.OPEN_ENDED,
}
INTENT_CONFIDENCE_THRESHOLD = 0.65


@dataclass(frozen=True)
class GoalEnrichment:
    goal: Goal
    proposed_intent: Intent
    confidence: float
    intent_applied: bool
    requirement_decision: str = "defer"
    missing_dimension: Optional[str] = None
    clarification_question: Optional[str] = None
    decision_reason: Optional[str] = None


class LLMGoalEnricher:
    """通过一次结构化 LLM 调用完成意图分类和购物约束抽取。"""

    def __init__(self, provider: BaseLLMProvider, agent_instructions: str = "") -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions

    async def enrich(self, goal: Goal) -> Goal:
        """只补充字段而不改变意图的兼容辅助方法。"""
        return (await self.classify_and_enrich(goal, allow_intent_override=False)).goal

    async def classify_and_enrich(
        self,
        goal: Goal,
        allow_intent_override: bool,
        marketplace_context: Optional[Dict[str, Any]] = None,
        memory_context: Optional[list] = None,
    ) -> GoalEnrichment:
        context = marketplace_context or {}
        ebay_instruction = ""
        if context.get("data_source") == "ebay_browse_api":
            ebay_instruction = (
                "当前商品源是 eBay Browse API。若用户表达商品搜索、推荐或查价意图，"
                "keyword 和 search_query 必须改写成适合目标 eBay 市场的简洁英文检索词：保留品牌、型号、"
                "容量等明确标识，翻译通用品类和属性，规范连写型号的空格；移除‘eBay/易贝/"
                "在 eBay 上’等平台字样。不得虚构型号是否存在、是否发布或价格；是否有结果"
                "交给搜索 API 判断。例如 iphone18promax 应规范为 iPhone 18 Pro Max。"
            )
        messages = [
            LLMMessage(
                "system",
                GOAL_ENRICHER_PROMPT.render(
                    self.agent_instructions,
                    extras=(ebay_instruction,) if ebay_instruction else (),
                ),
            ),
            LLMMessage(
                "user",
                json.dumps(
                    {
                        "message": goal.raw_text,
                        "marketplace_context": context,
                        "user_memories": memory_context or [],
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            ),
        ]
        data = await self.provider.complete_json(messages, GOAL_SCHEMA, max_tokens=500, temperature=0)
        proposed_intent = _intent(data.get("intent"))
        confidence = _confidence(data.get("confidence"))
        intent_applied = bool(
            allow_intent_override
            and proposed_intent in LLM_ROUTABLE_INTENTS
            and confidence >= INTENT_CONFIDENCE_THRESHOLD
            and proposed_intent != goal.intent
        )
        category = _optional_product_string(data.get("category")) or goal.category
        keyword = _optional_product_string(data.get("keyword")) or goal.keyword
        features = _merge_features(goal.features, data.get("features"))
        # 平台属于会触发外部商品源访问的用户选择，不能接受模型根据运行配置补出的默认值。
        # 规则解析器只会从用户文本或已确认的对话上下文中提取平台，因此以它为准。
        platform = goal.platform
        search_query = (
            _optional_product_string(data.get("search_query"))
            or _optional_product_string(data.get("keyword"))
            or goal.search_query
            or keyword
        )
        currency = _currency(data.get("currency")) or goal.currency
        requirement_decision = str(data.get("requirement_decision") or "defer")
        if requirement_decision not in {"execute", "clarify", "not_applicable"}:
            requirement_decision = "defer"
        missing_dimension = _optional_string(data.get("missing_dimension"))
        clarification_question = _optional_string(data.get("clarification_question"))
        decision_reason = _optional_string(data.get("decision_reason"))
        if requirement_decision == "clarify" and not clarification_question:
            requirement_decision = "defer"
        if requirement_decision != "clarify":
            missing_dimension = None
            clarification_question = None
        if (
            proposed_intent == Intent.OPEN_ENDED
            and goal.intent == Intent.OPEN_ENDED
            and confidence >= INTENT_CONFIDENCE_THRESHOLD
        ):
            category = None
            keyword = None
            features = []
            search_query = None
        elif _is_pure_social_message(goal.raw_text):
            category = None
            keyword = None
            features = []
            search_query = None
        enriched = replace(
            goal,
            intent=proposed_intent if intent_applied else goal.intent,
            category=category,
            keyword=keyword,
            budget_min_cents=_optional_cents(data.get("budget_min_cents"), goal.budget_min_cents),
            budget_max_cents=_optional_cents(data.get("budget_max_cents"), goal.budget_max_cents),
            features=features,
            platform=platform,
            search_query=search_query,
            currency=currency,
            action_type=(
                "write"
                if (proposed_intent if intent_applied else goal.intent) == Intent.PRICE_MONITOR_SET
                else "read"
            ),
        )
        return GoalEnrichment(
            enriched,
            proposed_intent,
            confidence,
            intent_applied,
            requirement_decision=requirement_decision,
            missing_dimension=missing_dimension,
            clarification_question=clarification_question,
            decision_reason=decision_reason,
        )


def _intent(value: Any) -> Intent:
    try:
        return Intent(value)
    except (TypeError, ValueError):
        return Intent.OPEN_ENDED


def _confidence(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return min(max(float(value), 0.0), 1.0)
    return 0.0


def _optional_string(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _optional_product_string(value: Any) -> Optional[str]:
    normalized = _optional_string(value)
    if normalized is None:
        return None
    lowered = normalized.lower()
    if _is_pure_social_message(lowered):
        return None
    if "预算" in lowered or any(token in lowered for token in ("块钱", "以内", "左右")):
        return None
    return normalized


def _is_pure_social_message(value: str) -> bool:
    normalized = "".join(str(value).lower().strip().split()).strip("，。！？!?~～")
    return normalized in {
        "你好",
        "您好",
        "嗨",
        "哈喽",
        "hello",
        "hi",
        "谢谢",
        "感谢",
        "再见",
        "拜拜",
    }


def _optional_cents(value: Any, fallback: Optional[int]) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return fallback


def _merge_features(existing: list, value: Any) -> list:
    incoming = value if isinstance(value, list) else []
    normalized = [item.strip() for item in incoming if isinstance(item, str) and item.strip()]
    return list(dict.fromkeys(existing + normalized))[:20]


def _platform(value: Any) -> Optional[str]:
    normalized = _optional_string(value)
    return normalized if normalized in {"ebay", "zhihu", "all"} else None


def _currency(value: Any) -> Optional[str]:
    normalized = _optional_string(value)
    if normalized is None:
        return None
    code = normalized.upper()
    return code if len(code) == 3 and code.isalpha() else None
