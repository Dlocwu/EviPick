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
from ..core.models import Goal, Plan
from ..core.prompts import DECISION_REVIEWER_PROMPT
from .schemas import LLMMessage
from .providers import BaseLLMProvider


REVIEW_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["accept", "replan", "clarify"]},
        "reason": {"type": "string", "minLength": 1},
        "missing_requirements": {"type": "array", "items": {"type": "string"}},
        "replan_instruction": {"type": ["string", "null"]},
        "clarification_question": {"type": ["string", "null"]},
    },
    "required": [
        "decision",
        "reason",
        "missing_requirements",
        "replan_instruction",
        "clarification_question",
    ],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class DecisionReview:
    decision: str
    reason: str
    missing_requirements: List[str]
    replan_instruction: Optional[str] = None
    clarification_question: Optional[str] = None

    def trace(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "missing_requirements": self.missing_requirements,
            "replan_instruction": self.replan_instruction,
            "clarification_question": self.clarification_question,
        }


class LLMDecisionReviewer:
    """依据用户 Goal 判断工具证据是否充分，且不虚构商品事实。"""

    def __init__(self, provider: BaseLLMProvider, agent_instructions: str = "") -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions

    async def review(
        self,
        goal: Goal,
        plan: Plan,
        evidence: EvidenceStore,
        execution_errors: Dict[str, Any],
    ) -> DecisionReview:
        payload = {
            "goal": {
                "raw_text": goal.raw_text,
                "category": goal.category,
                "keyword": goal.keyword,
                "search_query": goal.search_query,
                "platform": goal.platform,
                "currency": goal.currency,
                "budget_min_cents": goal.budget_min_cents,
                "budget_max_cents": goal.budget_max_cents,
                "features": goal.features,
            },
            "plan": [
                {
                    "step_id": step.step_id,
                    "tool": step.tool,
                    "sub_question": step.sub_question,
                }
                for step in plan.steps
            ],
            "evidence": evidence.llm_view(),
            "execution_errors": _safe_errors(execution_errors),
        }
        messages = [
            LLMMessage(
                "system",
                DECISION_REVIEWER_PROMPT.render(self.agent_instructions),
            ),
            LLMMessage("user", json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
        ]
        data = await self.provider.complete_json(
            messages, REVIEW_SCHEMA, max_tokens=700, temperature=0
        )
        decision = _decision(data.get("decision") or data.get("type"))
        if decision is None:
            raise ValueError("invalid review decision")
        reason = _string(data.get("reason")) or _string(data.get("reasoning"))
        if not reason:
            raise ValueError("review reason is required")
        missing = data.get("missing_requirements", data.get("missing", []))
        if isinstance(missing, str):
            missing = [missing]
        if not isinstance(missing, list):
            missing = []
        review = DecisionReview(
            decision=decision,
            reason=reason,
            missing_requirements=[
                item.strip() for item in missing if isinstance(item, str) and item.strip()
            ][:10],
            replan_instruction=(
                _string(data.get("replan_instruction"))
                or _string(data.get("instruction"))
            ),
            clarification_question=(
                _string(data.get("clarification_question"))
                or _string(data.get("question"))
            ),
        )
        critical = [
            step_id
            for step_id, detail in execution_errors.items()
            if isinstance(detail, dict) and detail.get("critical") is True
        ]
        if critical and review.decision == "accept":
            return DecisionReview(
                decision="replan",
                reason="关键工具步骤失败，当前证据不足以回答用户：%s" % "、".join(critical),
                missing_requirements=["恢复关键步骤：%s" % "、".join(critical)],
                replan_instruction=(
                    "避开失败的工具策略，使用允许的替代工具或调整查询参数；"
                    "不得基于缺失结果生成结论。"
                ),
            )
        return review


def _review_evidence(evidence: EvidenceStore) -> Dict[str, Any]:
    return evidence.llm_view()


def _safe_errors(errors: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for step_id, detail in errors.items():
        if isinstance(detail, dict):
            result[step_id] = {
                key: detail.get(key)
                for key in (
                    "tool",
                    "message",
                    "critical",
                    "retryable",
                    "kind",
                    "error_type",
                    "failed_dependencies",
                )
            }
        else:
            result[step_id] = {"message": str(detail)[:240]}
    return result


def _string(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _decision(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    aliases = {
        "accept": "accept",
        "accepted": "accept",
        "pass": "accept",
        "satisfied": "accept",
        "接受": "accept",
        "满足": "accept",
        "replan": "replan",
        "retry": "replan",
        "search_again": "replan",
        "重新规划": "replan",
        "重新搜索": "replan",
        "clarify": "clarify",
        "ask_user": "clarify",
        "追问": "clarify",
        "澄清": "clarify",
    }
    return aliases.get(normalized)
