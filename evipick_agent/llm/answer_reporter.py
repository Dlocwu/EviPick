from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, Optional

from ..evidence import EvidenceStore
from ..models import Answer, Goal, Issue, TimingScore
from ..prompts import ANSWER_REPORTER_PROMPT, ANSWER_REWRITER_PROMPT
from .models import LLMMessage
from .providers import BaseLLMProvider


ANSWER_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "answer": {"type": "string", "minLength": 1},
        "timing_conclusion": {
            "type": ["string", "null"],
            "enum": [score.value for score in TimingScore] + [None],
        },
    },
    "required": ["answer", "timing_conclusion"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class AnswerContext:
    stage: str = "final"
    ask_commerce: bool = False
    persona: Optional[Dict[str, Any]] = None


_DIMENSION_LABELS: Dict[str, str] = {
    "cost_performance": "性价比",
    "performance": "性能参数",
    "brand_quality": "品牌品质",
    "experience_reputation": "体验口碑",
    "imaging": "影像创作",
    "design": "外观设计",
}


def _persona_instruction(persona: Optional[Dict[str, Any]]) -> str:
    """把角色 persona 转成克制的人设指令；角色只改措辞和展示顺序，不改事实。"""
    if not isinstance(persona, dict) or not persona.get("name"):
        return ""
    parts = ["当前以带货博主角色「%s」的口吻回答。" % persona["name"]]
    if persona.get("tagline"):
        parts.append("人设：%s。" % persona["tagline"])
    if persona.get("catchphrase"):
        parts.append("口头禅：%s（可自然融入一次）。" % persona["catchphrase"])
    weights = persona.get("weights")
    if isinstance(weights, dict) and weights:
        top = sorted(
            weights.items(),
            key=lambda item: -float(item[1] or 0),
        )[:2]
        labels = [_DIMENSION_LABELS.get(str(key), str(key)) for key, _ in top]
        parts.append("选品偏好优先维度：%s；推荐理由优先从这些维度组织。" % "、".join(labels))
    ranked = persona.get("ranked")
    if isinstance(ranked, list) and ranked:
        titles = [
            str(entry.get("title"))
            for entry in ranked
            if isinstance(entry, dict) and entry.get("title")
        ]
        if titles:
            parts.append("推荐展示顺序按角色偏好排序，依次为：%s；请按此顺序展示，不要调换。" % "；".join(titles))
    parts.append(
        "排序依据可以表述为角色偏好权重（如“按我更看重的影像偏好排序”），"
        "但不得断言某款商品在某维度实测更强/更弱，除非 evidence 明确支持；"
        "证据不足时改用偏好表述（如“更符合你这次偏好的方向”）。"
        "角色只改变措辞和展示顺序，不得编造或修改 evidence 中的事实、价格和链接；"
        "人设要克制，不满嘴网络梗、不强行推销。"
    )
    return "".join(parts)


def _persona_payload(persona: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(persona, dict) or not persona.get("name"):
        return None
    allowed = ("persona_id", "name", "tagline", "catchphrase", "weights", "ranked")
    payload = {key: persona.get(key) for key in allowed if persona.get(key) is not None}
    return payload or None


class LLMAnswerReporter:
    """将经过验证的工具证据整理成面向用户的回答。

    模型负责措辞和信息优先级；EvidenceStore 和下游 Verifier 仍是商品事实的
    权威判断依据。
    """

    def __init__(self, provider: BaseLLMProvider, agent_instructions: str = "") -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions

    async def create(
        self,
        goal: Goal,
        evidence: EvidenceStore,
        context: Optional[AnswerContext] = None,
    ) -> Answer:
        current = context or AnswerContext()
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
                "target_price_cents": goal.target_price_cents,
            },
            "response_context": {
                "stage": current.stage,
                "ask_commerce": current.ask_commerce,
            },
            "evidence": evidence.llm_view(),
        }
        persona_payload = _persona_payload(current.persona)
        if persona_payload:
            payload["persona"] = persona_payload
        persona_text = _persona_instruction(current.persona)
        data = await self.provider.complete_json(
            [
                LLMMessage(
                    "system",
                    ANSWER_REPORTER_PROMPT.render(
                        self.agent_instructions,
                        extras=(persona_text,) if persona_text else (),
                    ),
                ),
                LLMMessage(
                    "user",
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ),
            ],
            ANSWER_SCHEMA,
            max_tokens=1800,
            temperature=0.2,
        )
        text = data.get("answer")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("answer reporter returned an empty answer")
        conclusion = data.get("timing_conclusion")
        timing = TimingScore(conclusion) if conclusion is not None else None
        return Answer(text.strip(), timing_conclusion=timing)

    async def rewrite(
        self,
        goal: Goal,
        evidence: EvidenceStore,
        previous: Answer,
        issues: list,
        context: Optional[AnswerContext] = None,
    ) -> Answer:
        current = context or AnswerContext()
        safe_issues = [
            {
                "code": issue.code,
                "severity": issue.severity,
                "value": issue.value,
            }
            for issue in issues
            if isinstance(issue, Issue)
        ]
        payload = {
            "goal": {
                "raw_text": goal.raw_text,
                "intent": goal.intent.value,
                "category": goal.category,
                "keyword": goal.keyword,
                "search_query": goal.search_query,
                "platform": goal.platform,
                "currency": goal.currency,
                "features": goal.features,
            },
            "response_context": {
                "stage": current.stage,
                "ask_commerce": current.ask_commerce,
            },
            "evidence": evidence.llm_view(),
            "rejected_answer": {
                "answer": previous.text[:6000],
                "timing_conclusion": (
                    previous.timing_conclusion.value
                    if previous.timing_conclusion is not None
                    else None
                ),
            },
            "verifier_issues": safe_issues,
        }
        persona_payload = _persona_payload(current.persona)
        if persona_payload:
            payload["persona"] = persona_payload
        persona_text = _persona_instruction(current.persona)
        data = await self.provider.complete_json(
            [
                LLMMessage(
                    "system",
                    ANSWER_REWRITER_PROMPT.render(
                        self.agent_instructions,
                        extras=(persona_text,) if persona_text else (),
                    ),
                ),
                LLMMessage(
                    "user",
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ),
            ],
            ANSWER_SCHEMA,
            max_tokens=1800,
            temperature=0,
        )
        text = data.get("answer")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("answer reporter returned an empty rewritten answer")
        conclusion = data.get("timing_conclusion")
        timing = TimingScore(conclusion) if conclusion is not None else None
        return Answer(text.strip(), timing_conclusion=timing)
