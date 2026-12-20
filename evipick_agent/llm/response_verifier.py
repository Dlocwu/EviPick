from __future__ import annotations

import json
from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    List,
    Optional,
)

from ..core.evidence import EvidenceStore
from ..core.models import Answer, Goal
from ..core.prompts import RESPONSE_VERIFIER_PROMPT
from .schemas import LLMMessage
from .providers import BaseLLMProvider


RESPONSE_VERIFICATION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verification_decision": {
            "type": "string",
            "enum": ["accept", "rewrite", "reject"],
        },
        "reason": {"type": "string", "minLength": 1},
        "issues": {"type": "array", "items": {"type": "string"}},
        "revised_answer": {"type": ["string", "null"]},
    },
    "required": [
        "verification_decision",
        "reason",
        "issues",
        "revised_answer",
    ],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class LLMResponseReview:
    decision: str
    reason: str
    issues: List[str]
    revised_answer: Optional[str] = None

    def trace(self) -> Dict[str, Any]:
        return {
            "source": "llm",
            "decision": self.decision,
            "reason": self.reason,
            "issues": self.issues,
            "rewritten": bool(self.revised_answer),
        }


class LLMResponseVerifier:
    """使用模型而非内容启发式规则判断最终用户回答。"""

    def __init__(
        self,
        provider: BaseLLMProvider,
        agent_instructions: str = "",
        max_attempts: int = 2,
    ) -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions
        self.max_attempts = max(1, int(max_attempts))

    async def verify(
        self,
        goal: Goal,
        evidence: EvidenceStore,
        draft: Answer,
        stage: str,
        persona: Optional[Dict[str, Any]] = None,
    ) -> LLMResponseReview:
        payload = {
            "goal": {
                "raw_text": goal.raw_text,
                "intent": goal.intent.value,
                "category": goal.category,
                "keyword": goal.keyword,
                "search_query": goal.search_query,
                "platform": goal.platform,
                "currency": goal.currency,
                "budget_min_cents": goal.budget_min_cents,
                "budget_max_cents": goal.budget_max_cents,
                "features": goal.features,
            },
            "stage": stage,
            "evidence": evidence.llm_view(),
            "draft_answer": draft.text,
            "timing_conclusion": (
                draft.timing_conclusion.value if draft.timing_conclusion else None
            ),
        }
        persona_payload = _persona_payload(persona)
        if persona_payload:
            payload["persona"] = persona_payload
        messages = [
            LLMMessage(
                "system",
                RESPONSE_VERIFIER_PROMPT.render(self.agent_instructions),
            ),
            LLMMessage(
                "user",
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            ),
        ]
        last_error: Optional[Exception] = None
        for _ in range(self.max_attempts):
            try:
                data = await self.provider.complete_json(
                    messages,
                    RESPONSE_VERIFICATION_SCHEMA,
                    max_tokens=1200,
                    temperature=0,
                )
                return _decode_review(data)
            except Exception as exc:
                last_error = exc
        assert last_error is not None
        raise last_error


def _persona_payload(persona: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(persona, dict) or not persona.get("name"):
        return None
    allowed = ("persona_id", "name", "tagline", "catchphrase", "voice", "weights", "ranked")
    payload = {key: persona.get(key) for key in allowed if persona.get(key) is not None}
    return payload or None


def _decode_review(data: Dict[str, Any]) -> LLMResponseReview:
    # 某些兼容模型服务的 JSON 对象模式弱于严格 JSON Schema。这里接受它们常见的
    # `{type: "json_object", content: {...}}` 外层结构，同时保持校验器内部协议严格。
    content = data.get("content")
    if isinstance(content, dict):
        data = content
    decision = str(
        data.get("verification_decision")
        or data.get("decision")
        or data.get("type")
        or ""
    ).strip().lower()
    if decision in {"replan", "clarify"}:
        decision = "reject"
    if decision not in {"accept", "rewrite", "reject"}:
        raise ValueError("invalid response verification decision")
    reason = str(data.get("reason") or "").strip()
    if not reason:
        raise ValueError("response verification reason is required")
    raw_issues = data.get("issues", data.get("missing_requirements"))
    issues = (
        [str(item).strip() for item in raw_issues if str(item).strip()][:10]
        if isinstance(raw_issues, list)
        else []
    )
    revised = data.get("revised_answer")
    revised_answer = revised.strip() if isinstance(revised, str) and revised.strip() else None
    if decision == "rewrite" and not revised_answer:
        raise ValueError("rewrite decision requires revised_answer")
    return LLMResponseReview(decision, reason, issues, revised_answer)
