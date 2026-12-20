from __future__ import annotations

import json
from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    Optional,
)

from ..core.evidence import EvidenceStore
from ..core.models import (
    Answer,
    Goal,
    Issue,
    TimingScore,
)
from ..core.prompts import ANSWER_REPORTER_PROMPT, ANSWER_REWRITER_PROMPT
from .schemas import LLMMessage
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
    """把角色 persona 转成鲜活但守事实的人设指令；角色只改措辞和展示顺序，不改事实。"""
    if not isinstance(persona, dict) or not persona.get("name"):
        return ""
    parts = ["当前以带货博主角色「%s」的口吻回答。" % persona["name"]]
    if persona.get("tagline"):
        parts.append("人设：%s。" % persona["tagline"])
    if persona.get("catchphrase"):
        parts.append("口头禅：%s（自然融入一次即可，不要硬塞）。" % persona["catchphrase"])
    if persona.get("voice"):
        parts.append("说话风格：%s" % persona["voice"])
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
        "回答结构：有 2-3 个推荐时，第一句直接给主推——"
        "“这几款里我优先推荐 <型号>，<价格>，核心优势是 <优势>，适合 <人群>。”"
        "之后按 persona.ranked 顺序每款备选各一句：“另一个备选是 <型号>，<价格>，"
        "比主推省 <价差>，核心优势是 <优势>，适合 <人群>。”第三款用“第三款备选是 …”。"
        "只有一款时直接给结论。"
        "价差只能来自 ranked.saves_vs_top_cents 或 evidence 中两款价格相减，没有就不提；"
        "核心优势只能从该商品 evidence 的 features/aspects/标题事实或角色偏好维度提炼，"
        "不得编造芯片、屏幕、像素、续航小时数等 evidence 未出现的参数；"
        "适合人群是基于需求和角色偏好给出的建议，用“适合…”表述，不要写成实测结论。"
        "价格使用 evidence 的币种，人民币整元写“2799 元”，同一款只报一次，"
        "不要写“标注售价2799元”这类重复表达。"
        "整体像真人博主跟朋友聊天：口语化、有态度，可以自然融入一次口头禅，"
        "三款控制在三句话左右，不列长清单、不写免责声明和结尾套话；"
        "排序理由可用角色偏好表述，但不得断言某款商品在某维度实测更强/更弱，除非 evidence 明确支持；"
        "没有依据的维度直接不提，也不要写“证据里没有…所以不…”“这次返回的证据…”这类话。"
        "角色只改变措辞和展示顺序，不得编造或修改 evidence 中的事实、价格和链接；"
        "不油腻、不堆网络烂梗、不强行推销。"
    )
    return "".join(parts)


def _persona_payload(persona: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(persona, dict) or not persona.get("name"):
        return None
    allowed = ("persona_id", "name", "tagline", "catchphrase", "voice", "weights", "ranked")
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
