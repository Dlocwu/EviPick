from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Set,
)

from .commerce import COMMERCE_SEARCH_TOOLS, canonical_commerce_tool_name
from .evidence import EvidenceStore
from .models import (
    ExecutionResult,
    Goal,
    Plan,
    PlanStep,
    Ref,
)
from ..runtime.logging_setup import (
    compact,
    logger,
    result_summary,
)
from .template_planner import topo_layers
from .registry import ToolRegistry
from .relevance import filter_search_result
from ..price.scope import price_context
from ..runtime.progress import report_progress


class PlanExecutor:
    def __init__(self, registry: ToolRegistry, max_retries: int = 2) -> None:
        self.registry = registry
        self.max_retries = max_retries

    async def execute(
        self,
        plan: Plan,
        run_id: str,
        evidence: EvidenceStore,
        previous_plan: Optional[Plan] = None,
        previous_execution: Optional[ExecutionResult] = None,
        previous_evidence: Optional[EvidenceStore] = None,
        goal: Optional[Goal] = None,
    ) -> ExecutionResult:
        log = logger("executor")
        started = time.monotonic()
        reusable = self.reusable_steps(
            plan,
            previous_plan,
            previous_execution,
            previous_evidence,
        )
        outputs: Dict[str, Any] = {}
        reused_steps: List[str] = []
        if previous_execution is not None and previous_evidence is not None:
            for step in plan.steps:
                if step.step_id not in reusable:
                    continue
                outputs[step.step_id] = previous_execution.outputs[step.step_id]
                record = previous_evidence.results[step.step_id]
                evidence.add(step.step_id, record["tool"], record["data"])
                reused_steps.append(step.step_id)
        errors: Dict[str, str] = {}
        error_details: Dict[str, Dict[str, Any]] = {}
        executed_steps: List[str] = []
        for layer in topo_layers(plan):
            runnable: List[PlanStep] = [
                step
                for step in layer
                if step.step_id not in reusable
                and not any(dep in errors for dep in step.depends_on)
            ]
            for step in layer:
                if step.step_id in reusable:
                    continue
                if step not in runnable:
                    errors[step.step_id] = "upstream dependency failed"
                    error_details[step.step_id] = {
                        "step_id": step.step_id,
                        "tool": step.tool,
                        "message": "upstream dependency failed",
                        "critical": step.critical,
                        "retryable": False,
                        "kind": "dependency",
                        "failed_dependencies": [
                            dependency for dependency in step.depends_on if dependency in errors
                        ],
                    }
            results = await asyncio.gather(
                *[self._run_step(step, outputs, run_id, goal) for step in runnable],
                return_exceptions=True,
            )
            for step, result in zip(runnable, results):
                executed_steps.append(step.step_id)
                if isinstance(result, Exception):
                    errors[step.step_id] = str(result)
                    error_details[step.step_id] = {
                        "step_id": step.step_id,
                        "tool": step.tool,
                        "message": str(result)[:240],
                        "critical": step.critical,
                        "retryable": getattr(result, "retryable", None),
                        "code": getattr(result, "code", None),
                        "kind": "tool",
                        "error_type": type(result).__name__,
                    }
                else:
                    outputs[step.step_id] = result
                    evidence.add(step.step_id, step.tool, result)
        execution = ExecutionResult(
            outputs=outputs,
            errors=errors,
            error_details=error_details,
            executed_steps=executed_steps,
            reused_steps=reused_steps,
            partial=bool(errors),
        )
        log.info(
            "plan.finish run_id=%s status=%s elapsed_ms=%d executed=%s reused=%s errors=%s",
            run_id,
            "partial" if execution.partial else "ok",
            int((time.monotonic() - started) * 1000),
            compact(executed_steps),
            compact(reused_steps),
            compact(sorted(errors)),
        )
        return execution

    def reusable_steps(
        self,
        plan: Plan,
        previous_plan: Optional[Plan],
        previous_execution: Optional[ExecutionResult],
        previous_evidence: Optional[EvidenceStore],
    ) -> Set[str]:
        if previous_plan is None or previous_execution is None or previous_evidence is None:
            return set()
        old_by_id = {step.step_id: step for step in previous_plan.steps}
        new_by_id = {step.step_id: step for step in plan.steps}
        reusable: Set[str] = set()
        pending = set(new_by_id)
        while pending:
            progressed = False
            for step_id in list(pending):
                new = new_by_id[step_id]
                old = old_by_id.get(step_id)
                if old is None:
                    pending.remove(step_id)
                    progressed = True
                    continue
                if any(dependency in pending for dependency in new.depends_on):
                    continue
                pending.remove(step_id)
                progressed = True
                spec = self.registry.get(new.tool)
                dependencies_reusable = all(
                    dependency in reusable for dependency in new.depends_on
                )
                if (
                    spec is not None
                    and spec.risk_level == "READ"
                    and _step_equivalent(old, new)
                    and dependencies_reusable
                    and step_id in previous_execution.outputs
                    and step_id in previous_evidence.results
                ):
                    reusable.add(step_id)
            if not progressed:
                break
        return reusable

    async def _run_step(self, step: PlanStep, outputs: Dict[str, Any], run_id: str, goal: Optional[Goal] = None) -> Dict[str, Any]:
        spec = self.registry.get(step.tool)
        if spec is None:
            raise RuntimeError("unknown tool: %s" % step.tool)
        log = logger("tool")
        resolve_started = time.monotonic()
        try:
            args = _resolve_refs(step.args, outputs)
            if step.tool == "price_monitor_create":
                if goal is None or goal.target_price_cents is None:
                    raise ValueError("monitor requires an explicit target price")
                candidates = [(item, output) for output in outputs.values() if isinstance(output, dict)
                              for item in output.get("items", []) if isinstance(item, dict)
                              and str(item.get("sku_id")) == str(args.get("sku_id"))]
                if not candidates:
                    raise ValueError("monitor requires a product from current search evidence")
                item, search = candidates[-1]
                context = price_context(item, search.get("source", ""),
                    **{key: search[key] for key in ("currency", "platform", "marketplace_id", "price_scope") if search.get(key) and not item.get(key)})
                if goal.currency and goal.currency.upper() != context["currency"]:
                    raise ValueError("target price currency differs from the offer currency")
                args = {"sku_id": item["sku_id"], "title": item["title"],
                        "material_url": item.get("material_url") or item.get("source_url"),
                        "current_price_cents": item["current_price_cents"],
                        "target_price_cents": goal.target_price_cents, **context}
        except Exception as exc:
            log.warning(
                "call.finish run_id=%s step=%s tool=%s status=error stage=argument_resolution elapsed_ms=%d error_type=%s error=%s",
                run_id,
                step.step_id,
                step.tool,
                int((time.monotonic() - resolve_started) * 1000),
                type(exc).__name__,
                str(exc)[:240],
            )
            raise
        idempotency_key = hashlib.sha256(
            (run_id + step.step_id + json.dumps(args, sort_keys=True, ensure_ascii=False)).encode("utf-8")
        ).hexdigest()
        last_error: Exception = RuntimeError("tool did not run")
        for attempt in range(self.max_retries + 1):
            started = time.monotonic()
            try:
                log.debug(
                    "call.start run_id=%s step=%s tool=%s attempt=%d args=%s",
                    run_id,
                    step.step_id,
                    step.tool,
                    attempt + 1,
                    compact(args),
                )
                report_progress("researching")
                result = await asyncio.wait_for(
                    spec.handler(_idempotency_key=idempotency_key, **args), timeout=60.0
                )
                if canonical_commerce_tool_name(step.tool) in COMMERCE_SEARCH_TOOLS:
                    result = filter_search_result(result, goal)
                log.info(
                    "call.finish run_id=%s step=%s tool=%s status=ok elapsed_ms=%d result=%s",
                    run_id,
                    step.step_id,
                    step.tool,
                    int((time.monotonic() - started) * 1000),
                    result_summary(result),
                )
                return result
            except Exception as exc:  # 执行器负责控制有边界的重试行为
                last_error = exc
                log.warning(
                    "call.finish run_id=%s step=%s tool=%s status=error elapsed_ms=%d error_type=%s error=%s",
                    run_id,
                    step.step_id,
                    step.tool,
                    int((time.monotonic() - started) * 1000),
                    type(exc).__name__,
                    str(exc)[:240],
                )
                if getattr(exc, "retryable", None) is False:
                    break
                if attempt < self.max_retries:
                    await asyncio.sleep(0.05 * (2 ** attempt))
        raise last_error


def _resolve_refs(value: Any, outputs: Dict[str, Any]) -> Any:
    if isinstance(value, Ref):
        if value.step_id not in outputs:
            raise KeyError("missing referenced step: %s" % value.step_id)
        return _select(outputs[value.step_id], value.path.split("."))
    if isinstance(value, dict):
        return {key: _resolve_refs(item, outputs) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_refs(item, outputs) for item in value]
    return value


def _select(value: Any, path: List[str]) -> Any:
    if not path:
        return value
    head, tail = path[0], path[1:]
    if head == "*":
        if not isinstance(value, list):
            raise TypeError("wildcard reference requires a list")
        return [_select(item, tail) for item in value]
    if isinstance(value, list):
        return _select(value[int(head)], tail)
    if isinstance(value, dict):
        return _select(value[head], tail)
    raise TypeError("cannot select %s from %r" % (head, value))


def _step_equivalent(old: PlanStep, new: PlanStep) -> bool:
    return (
        old.step_id == new.step_id
        and old.tool == new.tool
        and old.args == new.args
        and old.depends_on == new.depends_on
        and old.critical == new.critical
    )
