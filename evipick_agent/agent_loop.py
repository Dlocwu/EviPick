from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

from .commerce import COMMERCE_SEARCH_TOOLS
from .evidence import EvidenceStore
from .models import Goal, Ref
from .observability import compact, logger, safe_error
from .planner import allow_browser_fallback, validate_plan


AnalyzeEvidence = Callable[[Goal, EvidenceStore, str], Awaitable[Optional[Dict[str, Any]]]]


@dataclass
class AgentLoopResult:
    plan: Any
    planning: Any
    execution: Any
    evidence: EvidenceStore
    trace: List[Dict[str, Any]]
    xhs_analysis_trace: List[Dict[str, Any]]
    clarification: Optional[str]
    tool_calls_used: int
    commerce_searches_used: int


async def run_agent_loop(
    *,
    run_id: str,
    goal: Goal,
    plan: Any,
    planning: Any,
    execution: Any,
    evidence: EvidenceStore,
    route_tools: Sequence[str],
    registry: Any,
    executor: Any,
    llm_planner: Any,
    decision_reviewer: Any,
    use_llm_planner: bool,
    xhs_consent: Optional[bool],
    stored_xhs_models: List[Dict[str, Any]],
    commerce_confirmation: Optional[bool],
    jd_access_consent: Optional[bool],
    memory_context: List[Dict[str, Any]],
    max_review_rounds: int,
    max_agent_replans: int,
    max_tool_calls: int,
    max_commerce_searches: int,
    commerce_search_budget_enabled: bool,
    analyze_xhs_evidence: AnalyzeEvidence,
) -> AgentLoopResult:
    """运行有边界的“复核 → 重规划 → 执行”循环。

    本模块负责循环进度和预算；路由、首次规划及最终回答生成仍由 EviPickAgent 负责。
    """
    log = logger("agent")
    tool_calls_used = len(execution.executed_steps)
    commerce_searches_used = (
        _executed_tool_count(plan, execution, COMMERCE_SEARCH_TOOLS)
        if commerce_search_budget_enabled
        else 0
    )
    xhs_analysis_trace: List[Dict[str, Any]] = []
    initial_xhs_analysis = await analyze_xhs_evidence(goal, evidence, run_id)
    if initial_xhs_analysis is not None:
        xhs_analysis_trace.append(initial_xhs_analysis)
    trace: List[Dict[str, Any]] = []
    clarification: Optional[str] = None
    user_action_codes = _user_action_error_codes(execution)
    if user_action_codes:
        trace.append(
            {
                "round": 0,
                "status": "review_skipped",
                "reason": "user_action_required",
                "error_codes": user_action_codes,
            }
        )
        log.warning(
            "agent.loop.stop run_id=%s reason=user_action_required error_codes=%s",
            run_id,
            compact(user_action_codes),
        )

    should_review = bool(
        use_llm_planner
        and planning.source == "llm"
        and planning.action == "execute"
        and decision_reviewer is not None
        and not user_action_codes
    )
    replan_count = 0
    review_round = 0
    previous_failure_signature = _failure_signature(execution)
    while should_review and review_round < max_review_rounds:
        review_round += 1
        review_started = time.monotonic()
        try:
            log.debug(
                "llm.request run_id=%s provider=%s model=%s purpose=result_review round=%d",
                run_id,
                decision_reviewer.provider.provider_name,
                decision_reviewer.provider.model,
                review_round,
            )
            review = await decision_reviewer.review(
                goal, plan, evidence, execution.error_details
            )
            trace.append(
                {
                    "round": review_round,
                    "status": "reviewed",
                    "execution": {
                        "partial": execution.partial,
                        "errors": execution.error_details,
                        "evidence": evidence.summary(),
                        "executed_steps": execution.executed_steps,
                        "reused_steps": execution.reused_steps,
                    },
                    "review": review.trace(),
                }
            )
            log.info(
                "llm.response run_id=%s status=ok purpose=result_review round=%d elapsed_ms=%d decision=%s",
                run_id,
                review_round,
                int((time.monotonic() - review_started) * 1000),
                review.decision,
            )
        except Exception as exc:
            log.warning(
                "llm.response run_id=%s status=error purpose=result_review round=%d error_type=%s error=%s",
                run_id,
                review_round,
                type(exc).__name__,
                safe_error(exc),
            )
            trace.append(
                {
                    "round": review_round,
                    "status": "review_failed",
                    "error": safe_error(exc),
                }
            )
            break
        if review.decision == "accept":
            break
        if review.decision == "clarify":
            clarification = review.clarification_question or review.reason
            break
        if replan_count >= max_agent_replans:
            trace[-1]["replan_status"] = "limit_reached"
            trace[-1]["stop_reason"] = "replan_budget_exhausted"
            log.info(
                "agent.loop.stop run_id=%s reason=replan_budget_exhausted reviews=%d replans=%d",
                run_id,
                review_round,
                replan_count,
            )
            break
        replanning = await llm_planner.create(
            goal,
            registry,
            route_tools,
            xhs_consent=xhs_consent,
            xhs_models=stored_xhs_models,
            commerce_confirmation=commerce_confirmation,
            memory_context=memory_context,
            execution_feedback={
                "review": review.trace(),
                "previous_plan": [
                    {
                        "step_id": step.step_id,
                        "tool": step.tool,
                        "args": _trace_args(step.args),
                    }
                    for step in plan.steps
                ],
                "evidence": evidence.llm_view(),
                "execution_errors": execution.error_details,
            },
        )
        trace[-1]["replan"] = replanning.trace()
        if replanning.source != "llm":
            no_progress = any(
                violation.code == "NO_PROGRESS_REPLAN"
                for violation in replanning.violations
            )
            trace[-1]["replan_status"] = (
                "no_progress" if no_progress else "fallback_not_executed"
            )
            if no_progress:
                trace[-1]["stop_reason"] = "identical_successful_plan"
                log.info(
                    "agent.loop.stop run_id=%s reason=identical_successful_plan round=%d",
                    run_id,
                    review_round,
                )
            break
        if replanning.action == "clarify":
            clarification = (
                replanning.clarification_question
                or "还需要补充一个关键使用需求后才能继续。"
            )
            trace[-1]["replan_status"] = "clarification_required"
            break
        if jd_access_consent is True:
            allow_browser_fallback(replanning.plan)
        replan_violations = validate_plan(
            replanning.plan,
            registry,
            goal,
            allowed_tools=set(route_tools),
        )
        if replan_violations:
            trace[-1]["replan_status"] = "validation_failed"
            trace[-1]["replan_violations"] = [vars(item) for item in replan_violations]
            log.warning(
                "agent.loop.stop run_id=%s reason=replan_validation_failed violations=%s",
                run_id,
                compact([vars(item) for item in replan_violations]),
            )
            break
        if _plan_signature(replanning.plan) == _plan_signature(plan) and not execution.errors:
            trace[-1]["replan_status"] = "no_progress"
            trace[-1]["stop_reason"] = "identical_successful_plan"
            log.info(
                "agent.loop.stop run_id=%s reason=identical_successful_plan round=%d",
                run_id,
                review_round,
            )
            break

        previous_plan = plan
        previous_planning = planning
        previous_execution = execution
        previous_evidence = evidence
        plan = replanning.plan
        planning = replanning
        reusable_steps = executor.reusable_steps(
            plan,
            previous_plan,
            previous_execution,
            previous_evidence,
        )
        pending_steps = [
            step for step in plan.steps if step.step_id not in reusable_steps
        ]
        pending_commerce_searches = sum(
            step.tool in COMMERCE_SEARCH_TOOLS for step in pending_steps
        )
        if tool_calls_used + len(pending_steps) > max_tool_calls:
            trace[-1]["replan_status"] = "tool_budget_exceeded"
            trace[-1]["stop_reason"] = "tool_call_budget_exhausted"
            log.info(
                "agent.loop.stop run_id=%s reason=tool_call_budget_exhausted used=%d pending=%d limit=%d",
                run_id,
                tool_calls_used,
                len(pending_steps),
                max_tool_calls,
            )
            plan = previous_plan
            planning = previous_planning
            break
        if (
            commerce_search_budget_enabled
            and commerce_searches_used + pending_commerce_searches > max_commerce_searches
        ):
            trace[-1]["replan_status"] = "commerce_search_budget_exceeded"
            trace[-1]["stop_reason"] = "commerce_search_budget_exhausted"
            log.info(
                "agent.loop.stop run_id=%s reason=commerce_search_budget_exhausted used=%d pending=%d limit=%d",
                run_id,
                commerce_searches_used,
                pending_commerce_searches,
                max_commerce_searches,
            )
            plan = previous_plan
            planning = previous_planning
            break
        log.info(
            "planner.replan run_id=%s round=%d tools=%s",
            run_id,
            review_round,
            compact([step.tool for step in plan.steps]),
        )
        evidence = EvidenceStore.from_context(memory_context, stored_xhs_models)
        execution = await executor.execute(
            plan,
            run_id,
            evidence,
            previous_plan=previous_plan,
            previous_execution=previous_execution,
            previous_evidence=previous_evidence,
            goal=goal,
        )
        replan_count += 1
        tool_calls_used += len(execution.executed_steps)
        if commerce_search_budget_enabled:
            commerce_searches_used += _executed_tool_count(
                plan, execution, COMMERCE_SEARCH_TOOLS
            )
        replanned_xhs_analysis = await analyze_xhs_evidence(goal, evidence, run_id)
        if replanned_xhs_analysis is not None:
            xhs_analysis_trace.append(replanned_xhs_analysis)
        trace[-1]["replan_status"] = "executed"
        current_failure_signature = _failure_signature(execution)
        if (
            current_failure_signature
            and current_failure_signature == previous_failure_signature
        ):
            trace[-1]["stop_reason"] = "repeated_failure"
            log.info(
                "agent.loop.stop run_id=%s reason=repeated_failure signature=%s",
                run_id,
                compact(current_failure_signature),
            )
            break
        previous_failure_signature = current_failure_signature

    return AgentLoopResult(
        plan=plan,
        planning=planning,
        execution=execution,
        evidence=evidence,
        trace=trace,
        xhs_analysis_trace=xhs_analysis_trace,
        clarification=clarification,
        tool_calls_used=tool_calls_used,
        commerce_searches_used=commerce_searches_used,
    )


def _trace_args(value: Any) -> Any:
    if isinstance(value, Ref):
        return {"$ref": {"step_id": value.step_id, "path": value.path}}
    if isinstance(value, dict):
        return {key: _trace_args(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_trace_args(item) for item in value]
    return value


def _plan_signature(plan: Any) -> tuple:
    return tuple(
        (
            step.step_id,
            step.tool,
            repr(_trace_args(step.args)),
            tuple(step.depends_on),
            step.sub_question,
            step.critical,
        )
        for step in plan.steps
    )


def _failure_signature(execution: Any) -> tuple:
    return tuple(
        sorted(
            (
                step_id,
                str(detail.get("code") or detail.get("error_type") or detail.get("message") or ""),
            )
            for step_id, detail in execution.error_details.items()
            if isinstance(detail, dict)
        )
    )


def _executed_tool_count(plan: Any, execution: Any, tool_names: Any) -> int:
    tools_by_step = {step.step_id: step.tool for step in plan.steps}
    return sum(
        tools_by_step.get(step_id) in tool_names
        for step_id in execution.executed_steps
    )


def _user_action_error_codes(execution: Any) -> list:
    blocking = {
        "JD_LOGIN_REQUIRED",
        "CLI_NOT_INSTALLED",
        "JD_RATE_LIMITED",
        "JD_RESPONSE_TIMEOUT",
        "BROWSER_TIMEOUT",
        "BROWSER_SESSION_LOST",
        "JD_BROWSER_CONSENT_REQUIRED",
        "ANT_PLANET_EMPTY_RESULT",
        "ANT_PLANET_NOT_CONFIGURED",
        "ANT_PLANET_HTTP_ERROR",
        "ANT_PLANET_UNAVAILABLE",
        "ANT_PLANET_API_ERROR",
        "ANT_PLANET_INVALID_RESPONSE",
    }
    found = []
    for detail in execution.error_details.values():
        code = detail.get("code")
        if detail.get("critical") is True and code in blocking:
            found.append(code)
    return sorted(set(found))
