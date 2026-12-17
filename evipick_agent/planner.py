from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from .commerce import (
    COMMERCE_OFFER_DETAILS,
    COMMERCE_PRICE_HISTORY,
    COMMERCE_SEARCH,
    COMMERCE_SEARCH_MODELS,
    canonical_commerce_tool_name,
)
from .models import Goal, Intent, Plan, PlanStep, Ref, Violation


class TemplatePlanner:
    """安全的基线计划；推荐规划可由 LLM Planner 替代。"""

    def create(
        self,
        goal: Goal,
        xhs_consent: Optional[bool] = False,
        xhs_models: Optional[List[Dict[str, Any]]] = None,
        commerce_confirmation: Optional[bool] = None,
    ) -> Plan:
        if goal.intent == Intent.OPEN_ENDED:
            return Plan([])
        if goal.intent == Intent.BUDGET_ALLOCATE:
            # 路由器虽然能识别此意图，但预算分配求解器和多品类证据协议尚未实现，
            # 因此不能执行具有误导性的单关键词商品搜索。
            return Plan([])
        if goal.intent == Intent.PRICE_MONITOR_SET and goal.target_price_cents is None:
            return Plan([])

        search_args: Dict[str, object] = {
            "keyword": goal.search_query or goal.keyword or goal.raw_text,
            "sort_by": "comment_score",
            "page_size": 20,
        }
        if goal.budget_min_cents is not None:
            search_args["price_min"] = goal.budget_min_cents
        if goal.budget_max_cents is not None:
            search_args["price_max"] = goal.budget_max_cents

        if xhs_consent is True and goal.intent == Intent.PRODUCT_RECOMMEND:
            if xhs_models:
                if commerce_confirmation is not True:
                    return Plan([])
                return Plan([
                    PlanStep(
                        "search",
                        COMMERCE_SEARCH_MODELS,
                        {
                            "models": xhs_models[:3],
                            "price_min": goal.budget_min_cents,
                            "price_max": goal.budget_max_cents,
                        },
                        [],
                        "使用用户刚确认的小红书 Top3 型号查询当前商品源。",
                    ),
                    PlanStep(
                        "prices",
                        COMMERCE_OFFER_DETAILS,
                        {"sku_ids": Ref("search", "items.*.sku_id")},
                        ["search"],
                        "候选型号在当前商品源的报价与历史价格位置如何？",
                    ),
                ])
            review_target = "指定商品口碑复查" in goal.features
            extraction_tool = (
                "xhs_product_review" if review_target else "xhs_model_extract"
            )
            extraction_args: Dict[str, object] = {
                "notes": Ref("xhs_search", "items")
            }
            if review_target:
                extraction_args["product_name"] = goal.keyword or goal.category or goal.raw_text
            else:
                extraction_args["top_k"] = 10
            return Plan([
                PlanStep(
                    "xhs_search",
                    "xhs_search_feeds",
                    {"keyword": "%s 推荐" % (goal.keyword or goal.category or goal.raw_text), "max_notes": 12},
                    [],
                    "小红书公开笔记中提到了哪些具体商品型号？",
                ),
                PlanStep(
                    "xhs_models",
                    extraction_tool,
                    extraction_args,
                    ["xhs_search"],
                    (
                        "围绕用户指定商品整理有原帖链接的口碑证据。"
                        if review_target
                        else "从有来源链接的笔记中生成候选型号池，随后由 LLM 基于需求选出 Top3。"
                    ),
                ),
            ])

        steps = [
            PlanStep("search", COMMERCE_SEARCH, search_args, [], "有哪些满足需求的候选商品？"),
            PlanStep(
                "prices",
                COMMERCE_OFFER_DETAILS,
                {"sku_ids": Ref("search", "items.*.sku_id")},
                ["search"],
                "候选商品的实时价格与历史价格位置如何？",
            ),
        ]
        if goal.intent == Intent.TIMING_ADVICE:
            steps.append(
                PlanStep(
                    "timing",
                    COMMERCE_PRICE_HISTORY,
                    {
                        "sku_id": Ref("search", "items.0.sku_id"),
                        "category": goal.category or "other",
                    },
                    ["search", "prices"],
                    "现在是否是合适的购买时机？",
                    critical=False,
                )
            )
        if goal.intent == Intent.PRICE_MONITOR_SET:
            steps.append(
                PlanStep(
                    "monitor",
                    "price_monitor_create",
                    {
                        "sku_id": Ref("search", "items.0.sku_id"),
                        "title": Ref("search", "items.0.title"),
                        "material_url": Ref("search", "items.0.material_url"),
                        "current_price_cents": Ref("search", "items.0.current_price_cents"),
                        "target_price_cents": goal.target_price_cents,
                    },
                    ["search", "prices"],
                    "为选中的商品保存降价监控任务。",
                )
            )
        return Plan(steps)


def allow_browser_fallback(plan: Plan) -> None:
    """将商品搜索步骤标记为允许使用已获授权的京东浏览器。"""
    for step in plan.steps:
        canonical_tool = canonical_commerce_tool_name(step.tool)
        if canonical_tool in {COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS}:
            step.args = dict(step.args)
            step.args["allow_browser_fallback"] = True


def validate_plan(
    plan: Plan,
    registry: object,
    goal: Goal,
    allowed_tools: Optional[Set[str]] = None,
) -> List[Violation]:
    violations: List[Violation] = []
    ids = [step.step_id for step in plan.steps]
    if len(ids) != len(set(ids)):
        violations.append(Violation("DUPLICATE_STEP_ID"))
    if len(plan.steps) > goal.max_steps:
        violations.append(Violation("TOO_MANY_STEPS"))
    known_ids = set(ids)
    steps_by_id = {step.step_id: step for step in plan.steps}
    for step in plan.steps:
        canonical_tool = canonical_commerce_tool_name(step.tool)
        if registry.get(step.tool) is None:
            violations.append(Violation("UNKNOWN_TOOL", step.step_id))
        elif allowed_tools is not None and step.tool not in allowed_tools:
            violations.append(Violation("TOOL_NOT_ALLOWED", step.step_id, step.tool))
        for dependency in step.depends_on:
            if dependency not in known_ids:
                violations.append(Violation("UNKNOWN_DEPENDENCY", step.step_id, dependency))
        for ref in _walk_refs(step.args):
            if ref.step_id not in step.depends_on:
                violations.append(Violation("REF_NOT_DEPENDENCY", step.step_id, ref.step_id))
        if canonical_tool == COMMERCE_OFFER_DETAILS:
            sku_ref = step.args.get("sku_ids")
            if not isinstance(sku_ref, Ref) or sku_ref.step_id not in step.depends_on:
                violations.append(Violation("HARDCODED_SKU_ID", step.step_id))
            elif (
                sku_ref.step_id not in steps_by_id
                or canonical_commerce_tool_name(steps_by_id[sku_ref.step_id].tool)
                not in {COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS}
            ):
                violations.append(Violation("INVALID_SKU_SOURCE", step.step_id, sku_ref.step_id))
        spec = registry.get(step.tool)
        if spec:
            violations.extend(spec.validate_args(step.args, step.step_id))
    if _has_cycle(plan):
        violations.append(Violation("CYCLE_DETECTED"))
    return violations


def topo_layers(plan: Plan) -> List[List[PlanStep]]:
    remaining = {step.step_id: step for step in plan.steps}
    completed: Set[str] = set()
    layers: List[List[PlanStep]] = []
    while remaining:
        layer = [step for step in remaining.values() if set(step.depends_on) <= completed]
        if not layer:
            raise ValueError("plan contains a dependency cycle")
        layers.append(layer)
        for step in layer:
            completed.add(step.step_id)
            del remaining[step.step_id]
    return layers


def _walk_refs(value: object) -> Iterable[Ref]:
    if isinstance(value, Ref):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_refs(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_refs(item)


def _has_cycle(plan: Plan) -> bool:
    try:
        topo_layers(plan)
        return False
    except ValueError:
        return True
