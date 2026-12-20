from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Sequence,
)

from ..core.commerce import (
    COMMERCE_OFFER_DETAILS,
    COMMERCE_SEARCH,
    COMMERCE_SEARCH_MODELS,
    canonical_commerce_tool_name,
)
from ..core.models import (
    Goal,
    Intent,
    Plan,
    PlanStep,
    Ref,
    Violation,
)
from ..core.template_planner import TemplatePlanner, validate_plan
from ..core.prompts import (
    PLANNER_PROMPT,
    PLANNER_STAGE_COMMERCE_CONFIRMED,
    PLANNER_STAGE_DEFAULT,
    PLANNER_STAGE_PUBLIC_FEEDBACK,
)
from ..core.registry import ToolRegistry
from .schemas import LLMMessage, LLMProviderError
from .providers import BaseLLMProvider


PLAN_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["execute", "clarify"]},
        "clarification_question": {"type": ["string", "null"]},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "step_id": {"type": "string", "minLength": 1},
                    "tool": {"type": "string", "minLength": 1},
                    "args_json": {"type": "string", "minLength": 2},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "sub_question": {"type": "string", "minLength": 1},
                    "critical": {"type": "boolean"},
                },
                "required": [
                    "step_id",
                    "tool",
                    "args_json",
                    "depends_on",
                    "sub_question",
                    "critical",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["action", "clarification_question", "steps"],
    "additionalProperties": False,
}


@dataclass
class PlanningOutcome:
    plan: Plan
    source: str
    attempts: int = 0
    fallback_reason: Optional[str] = None
    violations: List[Violation] = field(default_factory=list)
    validation_history: List[List[Violation]] = field(default_factory=list)
    action: str = "execute"
    clarification_question: Optional[str] = None

    def trace(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "attempts": self.attempts,
            "fallback_reason": self.fallback_reason,
            "violations": [vars(item) for item in self.violations],
            "validation_history": [
                [vars(item) for item in attempt] for attempt in self.validation_history
            ],
            "action": self.action,
            "clarification_question": self.clarification_question,
        }


class LLMPlanner:
    """生成受约束的工具有向无环图，并提供校验和模板降级。"""

    def __init__(
        self,
        provider: BaseLLMProvider,
        fallback: Optional[TemplatePlanner] = None,
        max_replans: int = 2,
        agent_instructions: str = "",
    ) -> None:
        self.provider = provider
        self.fallback = fallback or TemplatePlanner()
        self.max_replans = max(0, int(max_replans))
        self.agent_instructions = agent_instructions

    async def create(
        self,
        goal: Goal,
        registry: ToolRegistry,
        allowed_tools: Sequence[str],
        zhihu_consent: Optional[bool] = False,
        zhihu_models: Optional[List[Dict[str, Any]]] = None,
        commerce_confirmation: Optional[bool] = None,
        execution_feedback: Optional[Dict[str, Any]] = None,
        memory_context: Optional[List[Dict[str, Any]]] = None,
    ) -> PlanningOutcome:
        fallback_plan = self.fallback.create(
            goal,
            zhihu_consent=zhihu_consent,
            zhihu_models=zhihu_models,
            commerce_confirmation=commerce_confirmation,
        )
        available = [
            name
            for name in dict.fromkeys(
                canonical_commerce_tool_name(item) for item in allowed_tools
            )
            if registry.get(name)
        ]
        if not fallback_plan.steps or not available:
            return PlanningOutcome(fallback_plan, "policy_template")

        violations: List[Violation] = []
        validation_history: List[List[Violation]] = []
        previous_plan: Optional[Dict[str, Any]] = None
        for attempt in range(1, self.max_replans + 2):
            try:
                data = await self.provider.complete_json(
                    self._messages(
                        goal,
                        registry,
                        available,
                        previous_plan,
                        violations,
                        execution_feedback,
                        zhihu_consent,
                        zhihu_models or [],
                        commerce_confirmation,
                        memory_context or [],
                    ),
                    PLAN_SCHEMA,
                    max_tokens=1800,
                    temperature=0,
                )
            except LLMProviderError as exc:
                return PlanningOutcome(
                    fallback_plan,
                    "template_fallback",
                    attempts=attempt,
                    fallback_reason=type(exc).__name__,
                    violations=violations,
                    validation_history=validation_history,
                )
            try:
                plan, action, clarification_question = _decode_plan(data)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                violations = [Violation("INVALID_PLAN", detail=str(exc)[:240])]
                validation_history.append(list(violations))
                previous_plan = data
                continue
            if action == "clarify":
                if not clarification_question:
                    violations = [Violation("MISSING_CLARIFICATION_QUESTION")]
                    validation_history.append(list(violations))
                    previous_plan = data
                    continue
                return PlanningOutcome(
                    Plan([]),
                    "llm",
                    attempts=attempt,
                    validation_history=validation_history,
                    action="clarify",
                    clarification_question=clarification_question,
                )
            violations = validate_plan(plan, registry, goal, allowed_tools=set(available))
            violations.extend(
                _decision_contract_violations(
                    plan,
                    goal,
                    zhihu_consent=zhihu_consent,
                    zhihu_models=zhihu_models or [],
                    commerce_confirmation=commerce_confirmation,
                )
            )
            if (
                execution_feedback is not None
                and not execution_feedback.get("execution_errors")
                and _feedback_plan(plan)
                == _canonical_feedback_plan(execution_feedback.get("previous_plan"))
            ):
                violations.append(Violation("NO_PROGRESS_REPLAN"))
            if not violations:
                return PlanningOutcome(
                    plan,
                    "llm",
                    attempts=attempt,
                    validation_history=validation_history,
                )
            validation_history.append(list(violations))
            previous_plan = data

        return PlanningOutcome(
            fallback_plan,
            "template_fallback",
            attempts=self.max_replans + 1,
            fallback_reason="validation_failed",
            violations=violations,
            validation_history=validation_history,
        )

    def _messages(
        self,
        goal: Goal,
        registry: ToolRegistry,
        allowed_tools: Sequence[str],
        previous_plan: Optional[Dict[str, Any]],
        violations: Sequence[Violation],
        execution_feedback: Optional[Dict[str, Any]],
        zhihu_consent: Optional[bool],
        zhihu_models: List[Dict[str, Any]],
        commerce_confirmation: Optional[bool],
        memory_context: List[Dict[str, Any]],
    ) -> List[LLMMessage]:
        contracts = []
        for name in allowed_tools:
            spec = registry.get(name)
            if spec is None:
                continue
            contracts.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "required_args": spec.required,
                    "risk_level": spec.risk_level,
                    "max_items": spec.max_items,
                }
            )
        if zhihu_consent is True and not zhihu_models:
            stage_instruction = PLANNER_STAGE_PUBLIC_FEEDBACK
        elif zhihu_models and commerce_confirmation is True:
            stage_instruction = PLANNER_STAGE_COMMERCE_CONFIRMED
        else:
            stage_instruction = PLANNER_STAGE_DEFAULT
        system = PLANNER_PROMPT.render(
            self.agent_instructions, extras=(stage_instruction,)
        )
        payload: Dict[str, Any] = {
            "goal": {
                "raw_text": goal.raw_text,
                "intent": goal.intent.value,
                "category": goal.category,
                "keyword": goal.keyword,
                "search_query": goal.search_query,
                "platform": goal.platform,
                "currency": goal.currency,
                "action_type": goal.action_type,
                "budget_min_cents": goal.budget_min_cents,
                "budget_max_cents": goal.budget_max_cents,
                "features": goal.features,
                "max_steps": goal.max_steps,
            },
            "available_tools": contracts,
            "workflow_context": {
                "zhihu_consent": zhihu_consent,
                "zhihu_models": zhihu_models or [],
                "commerce_confirmation": commerce_confirmation,
                "user_memories": memory_context,
            },
        }
        if previous_plan is not None:
            payload["previous_plan"] = previous_plan
            payload["violations"] = [vars(item) for item in violations]
            payload["instruction"] = "修复全部 violations，输出新的完整计划，不要解释。"
        if execution_feedback is not None:
            payload["execution_feedback"] = execution_feedback
            payload["instruction"] = (
                "上一轮工具结果未满足 Goal。根据 execution_feedback 调整搜索词或工具策略，"
                "输出新的完整计划；不要重复无效计划，不要编造证据。"
            )
        return [
            LLMMessage("system", system),
            LLMMessage("user", json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
        ]


def _decode_plan(data: Dict[str, Any]):
    action = data.get("action", "execute")
    if action not in {"execute", "clarify"}:
        raise ValueError("plan action must be execute or clarify")
    clarification_question = _optional_string(data.get("clarification_question"))
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        raise ValueError("plan.steps must be a list")
    steps: List[PlanStep] = []
    for raw in raw_steps:
        if not isinstance(raw, dict):
            raise ValueError("plan step must be an object")
        args_json = raw.get("args_json")
        if not isinstance(args_json, str):
            raise ValueError("plan step args_json must be a string")
        args = json.loads(args_json)
        if not isinstance(args, dict):
            raise ValueError("plan step args_json must decode to an object")
        depends_on = raw.get("depends_on")
        if not isinstance(depends_on, list) or not all(isinstance(item, str) for item in depends_on):
            raise ValueError("plan step depends_on must be a string list")
        steps.append(
            PlanStep(
                step_id=_required_string(raw.get("step_id"), "step_id"),
                tool=canonical_commerce_tool_name(
                    _required_string(raw.get("tool"), "tool")
                ),
                args=_decode_refs(args),
                depends_on=depends_on,
                sub_question=_required_string(raw.get("sub_question"), "sub_question"),
                critical=raw.get("critical") is not False,
            )
        )
    return Plan(steps), action, clarification_question


def _decode_refs(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"$ref"}:
            ref = value["$ref"]
            if not isinstance(ref, dict) or set(ref) != {"step_id", "path"}:
                raise ValueError("invalid $ref object")
            return Ref(
                _required_string(ref.get("step_id"), "$ref.step_id"),
                _required_string(ref.get("path"), "$ref.path"),
            )
        return {key: _decode_refs(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode_refs(item) for item in value]
    return value


def _required_string(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("%s must be a non-empty string" % field_name)
    return value.strip()


def _optional_string(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _feedback_plan(plan: Plan) -> List[Dict[str, Any]]:
    return [
        {
            "step_id": step.step_id,
            "tool": step.tool,
            "args": _encode_refs(step.args),
        }
        for step in plan.steps
    ]


def _canonical_feedback_plan(value: Any) -> Any:
    if not isinstance(value, list):
        return value
    normalized = []
    for item in value:
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        current = dict(item)
        if isinstance(current.get("tool"), str):
            current["tool"] = canonical_commerce_tool_name(current["tool"])
        normalized.append(current)
    return normalized


def _encode_refs(value: Any) -> Any:
    if isinstance(value, Ref):
        return {"$ref": {"step_id": value.step_id, "path": value.path}}
    if isinstance(value, dict):
        return {key: _encode_refs(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_encode_refs(item) for item in value]
    return value


def _decision_contract_violations(
    plan: Plan,
    goal: Goal,
    zhihu_consent: Optional[bool] = False,
    zhihu_models: Optional[List[Dict[str, Any]]] = None,
    commerce_confirmation: Optional[bool] = None,
) -> List[Violation]:
    if goal.intent != Intent.PRODUCT_RECOMMEND:
        return []
    if zhihu_consent is True and not zhihu_models:
        search = [step for step in plan.steps if step.tool == "zhihu_search_feeds"]
        extract = [
            step
            for step in plan.steps
            if step.tool in {"zhihu_model_extract", "zhihu_product_review"}
        ]
        issues: List[Violation] = []
        if not search:
            issues.append(Violation("MISSING_ZHIHU_SEARCH"))
        elif not any(step.step_id == "zhihu_search" for step in search):
            issues.append(Violation("NONSTANDARD_OUTPUT_SLOT", search[0].step_id, "zhihu_search"))
        elif any(not step.critical for step in search):
            issues.append(Violation("REQUIRED_STEP_NOT_CRITICAL", "zhihu_search"))
        if not extract:
            issues.append(Violation("MISSING_ZHIHU_MODEL_EXTRACTION"))
        elif not any(step.step_id == "zhihu_models" for step in extract):
            issues.append(Violation("NONSTANDARD_OUTPUT_SLOT", extract[0].step_id, "zhihu_models"))
        elif any(not step.critical for step in extract):
            issues.append(Violation("REQUIRED_STEP_NOT_CRITICAL", "zhihu_models"))
        for step in extract:
            notes_ref = step.args.get("notes")
            if not (
                isinstance(notes_ref, Ref)
                and notes_ref.step_id == "zhihu_search"
                and notes_ref.path == "items"
                and "zhihu_search" in step.depends_on
            ):
                issues.append(
                    Violation(
                        "INVALID_ZHIHU_NOTES_SOURCE",
                        step.step_id,
                        "notes must reference zhihu_search.items",
                    )
                )
        if (
            "指定商品口碑复查" in goal.features
            and extract
            and not any(step.tool == "zhihu_product_review" for step in extract)
        ):
            issues.append(Violation("MISSING_ZHIHU_PRODUCT_REVIEW", "zhihu_models"))
        if any(step.tool in {COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS} for step in plan.steps):
            issues.append(Violation("COMMERCE_BEFORE_USER_CONFIRMATION"))
        return issues
    if zhihu_models and commerce_confirmation is not True:
        return [Violation("COMMERCE_CONFIRMATION_REQUIRED")] if plan.steps else []
    candidate_tools = {COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS}
    candidates = [step for step in plan.steps if step.tool in candidate_tools]
    prices = [step for step in plan.steps if step.tool == COMMERCE_OFFER_DETAILS]
    issues: List[Violation] = []
    if not candidates:
        issues.append(Violation("MISSING_CANDIDATE_SEARCH"))
    elif not any(step.step_id == "search" for step in candidates):
        issues.append(Violation("NONSTANDARD_OUTPUT_SLOT", candidates[0].step_id, "search"))
    elif any(not step.critical for step in candidates):
        issues.append(Violation("REQUIRED_STEP_NOT_CRITICAL", "search"))
    if not prices:
        issues.append(Violation("MISSING_PRICE_VERIFICATION"))
    elif not any(step.step_id == "prices" for step in prices):
        issues.append(Violation("NONSTANDARD_OUTPUT_SLOT", prices[0].step_id, "prices"))
    elif any(not step.critical for step in prices):
        issues.append(Violation("REQUIRED_STEP_NOT_CRITICAL", "prices"))
    for step in candidates:
        if (
            goal.budget_min_cents is not None
            and step.args.get("price_min") != goal.budget_min_cents
        ):
            issues.append(Violation("BUDGET_CONSTRAINT_MISSING", step.step_id, "price_min"))
        if (
            goal.budget_max_cents is not None
            and step.args.get("price_max") != goal.budget_max_cents
        ):
            issues.append(Violation("BUDGET_CONSTRAINT_MISSING", step.step_id, "price_max"))
    return issues
