from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from dataclasses import replace
from typing import Any, Dict, Optional

from .commerce import COMMERCE_OFFER_DETAILS, COMMERCE_SEARCH, COMMERCE_SEARCH_TOOLS, migrate_legacy_registry
from .evidence import EvidenceStore
from .env import load_dotenv
from .agent_loop import run_agent_loop
from .progress import report_progress
from .principal import current_write_guard
from .executor import PlanExecutor
from .llm.answer_reporter import AnswerContext, LLMAnswerReporter
from .llm.config import create_provider, load_llm_config
from .llm.conversation_responder import LLMConversationResponder
from .llm.goal_enricher import LLMGoalEnricher
from .llm.memory_extractor import LLMMemoryExtractor
from .llm.planner import LLMPlanner, PlanningOutcome
from .llm.reviewer import LLMDecisionReviewer
from .llm.response_verifier import LLMResponseVerifier
from .llm.xhs_analyzer import LLMXHSEvidenceAnalyzer
from .llm.providers import BaseLLMProvider
from .memory import MemoryRecord, MemoryRepository
from .models import AgentResponse, Answer, Goal, Intent, Issue, Plan, Verdict, Violation
from .observability import compact, logger, safe_error, sanitize_text
from .planner import TemplatePlanner, allow_browser_fallback, validate_plan
from .prompting import load_agent_instructions
from .registry import ToolRegistry
from .relevance import filter_search_result
from .reporter import DeterministicReporter
from .router import ROUTES, FallbackIntentRouter, PolicyRouter, extract_jd_sku, parse_goal
from .tools import (
    build_ebay_registry,
    build_jd_browser_registry,
    build_jd_hybrid_registry,
    build_mock_registry,
    register_xhs_tools,
)
from .verifier import Verifier

class EviPickAgent:
    def __init__(
        self,
        registry: ToolRegistry,
        router: Optional[FallbackIntentRouter] = None,
        policy_router: Optional[PolicyRouter] = None,
        planner: Optional[TemplatePlanner] = None,
        reporter: Optional[DeterministicReporter] = None,
        verifier: Optional[Verifier] = None,
        llm_provider: Optional[BaseLLMProvider] = None,
        data_source: str = "custom",
        max_review_rounds: Optional[int] = None,
        max_agent_replans: Optional[int] = None,
        max_tool_calls: Optional[int] = None,
        max_commerce_searches: Optional[int] = None,
        max_jd_searches: Optional[int] = None,
        memory_repository: Optional[MemoryRepository] = None,
    ) -> None:
        migrate_legacy_registry(registry)
        self.registry = registry
        self.router = router or FallbackIntentRouter()
        self.policy_router = policy_router or PolicyRouter()
        self.planner = planner or TemplatePlanner()
        self.reporter = reporter or DeterministicReporter()
        self.verifier = verifier or Verifier()
        self.executor = PlanExecutor(registry)
        self.agent_instructions = load_agent_instructions() if llm_provider else ""
        self.llm_provider = llm_provider
        self.goal_enricher = (
            LLMGoalEnricher(llm_provider, self.agent_instructions) if llm_provider else None
        )
        self.llm_planner = (
            LLMPlanner(llm_provider, self.planner, agent_instructions=self.agent_instructions)
            if llm_provider else None
        )
        self.decision_reviewer = (
            LLMDecisionReviewer(llm_provider, self.agent_instructions) if llm_provider else None
        )
        self.xhs_analyzer = (
            LLMXHSEvidenceAnalyzer(llm_provider, self.agent_instructions) if llm_provider else None
        )
        self.conversation_responder = (
            LLMConversationResponder(llm_provider, self.agent_instructions)
            if llm_provider else None
        )
        self.answer_reporter = (
            LLMAnswerReporter(llm_provider, self.agent_instructions)
            if llm_provider else None
        )
        self.response_verifier = (
            LLMResponseVerifier(llm_provider, self.agent_instructions)
            if llm_provider else None
        )
        self.memory_repository = memory_repository
        self.memory_extractor = (
            LLMMemoryExtractor(llm_provider, self.agent_instructions)
            if llm_provider and memory_repository is not None
            else None
        )
        self.data_source = data_source
        self.max_review_rounds = _bounded_int(
            max_review_rounds,
            os.environ.get("EVIPICK_AGENT_MAX_REVIEW_ROUNDS"),
            default=3,
            minimum=1,
            maximum=10,
        )
        self.max_agent_replans = _bounded_int(
            max_agent_replans,
            os.environ.get("EVIPICK_AGENT_MAX_REPLANS"),
            default=min(2, self.max_review_rounds - 1),
            minimum=0,
            maximum=self.max_review_rounds - 1,
        )
        self.max_tool_calls = _bounded_int(
            max_tool_calls,
            os.environ.get("EVIPICK_AGENT_MAX_TOOL_CALLS"),
            default=8,
            minimum=1,
            maximum=100,
        )
        self.max_commerce_searches = _bounded_int(
            max_commerce_searches if max_commerce_searches is not None else max_jd_searches,
            os.environ.get("EVIPICK_AGENT_MAX_COMMERCE_SEARCHES")
            or os.environ.get("EVIPICK_AGENT_MAX_JD_SEARCHES"),
            default=1,
            minimum=0,
            maximum=20,
        )
        monitor_tool = self.registry.get("price_monitor_create")
        monitor_owner = getattr(monitor_tool.handler, "__self__", None) if monitor_tool else None
        self.monitor_store = getattr(monitor_owner, "store", None)
        search_tool = self.registry.get(COMMERCE_SEARCH)
        search_owner = getattr(search_tool.handler, "__self__", None) if search_tool else None
        self.price_history_store = getattr(search_owner, "history_store", None)

    async def _recall_memories(
        self,
        user_id: Optional[str],
        category: Optional[str],
    ) -> tuple:
        if self.memory_repository is None:
            return [], {"enabled": False, "reason": "repository_not_configured"}
        if not user_id:
            return [], {"enabled": True, "recalled": 0, "reason": "anonymous_user"}
        try:
            records = await asyncio.to_thread(
                self.memory_repository.list_relevant,
                user_id,
                category,
                8,
            )
        except Exception as exc:
            logger("agent").warning(
                "memory.recall status=error error_type=%s error=%s",
                type(exc).__name__,
                safe_error(exc),
            )
            return [], {
                "enabled": True,
                "recalled": 0,
                "status": "error",
                "error_type": type(exc).__name__,
            }
        context = [_memory_prompt_view(record) for record in records[:8]]
        return context, {
            "enabled": True,
            "status": "ok",
            "recalled": len(context),
            "memory_ids": [item["memory_id"] for item in context],
        }

    async def remember_turn(
        self,
        user_id: Optional[str],
        session_id: str,
        turn_id: int,
        user_text: str,
        response: AgentResponse,
    ) -> Dict[str, Any]:
        """在来源对话轮次存在后，持久化用户明确表达的长期偏好。"""
        if self.memory_repository is None or self.memory_extractor is None:
            return {"enabled": False, "stored": 0}
        if not user_id:
            return {"enabled": True, "stored": 0, "reason": "anonymous_user"}
        try:
            extracted = await self.memory_extractor.extract(
                user_text,
                response.trace.get("goal") if isinstance(response.trace, dict) else None,
            )
            stored_ids = []
            for item in extracted:
                normalized_key = "|".join(
                    [
                        user_id,
                        item.memory_type,
                        item.category or "",
                        item.attribute_name or "",
                        item.value or item.content,
                        item.polarity,
                    ]
                ).lower()
                memory = MemoryRecord(
                    user_id=user_id,
                    memory_type=item.memory_type,
                    content=item.content,
                    category=item.category,
                    attribute_name=item.attribute_name,
                    structured_value={"value": item.value} if item.value else {},
                    polarity=item.polarity,
                    confidence=item.confidence,
                    source_session_id=session_id,
                    source_turn_id=turn_id,
                    memory_id=str(uuid.uuid5(uuid.NAMESPACE_URL, normalized_key)),
                )
                def persist_memory(record=memory):
                    with current_write_guard.get()():
                        self.memory_repository.upsert(record)
                await asyncio.to_thread(persist_memory)
                stored_ids.append(memory.memory_id)
            return {
                "enabled": True,
                "status": "ok",
                "stored": len(stored_ids),
                "memory_ids": stored_ids,
            }
        except Exception as exc:
            logger("agent").warning(
                "memory.write status=error error_type=%s error=%s",
                type(exc).__name__,
                safe_error(exc),
            )
            return {
                "enabled": True,
                "status": "error",
                "stored": 0,
                "error_type": type(exc).__name__,
            }

    async def _analyze_xhs_evidence(
        self,
        goal: Goal,
        evidence: EvidenceStore,
        run_id: str,
    ) -> Optional[Dict[str, Any]]:
        if self.xhs_analyzer is None:
            return None
        notes = evidence.result_data("xhs_search").get("items", [])
        extracted = evidence.result_data("xhs_models")
        candidates = extracted.get("models", [])
        if not notes or not candidates:
            return None
        if extracted.get("analysis_source") == "llm":
            return {
                "status": "reused",
                "source": "llm",
                "candidate_count": extracted.get("candidate_count", len(candidates)),
                "selected_count": len(candidates),
                "selected_models": [
                    str(item.get("model", ""))
                    for item in candidates
                    if isinstance(item, dict) and item.get("model")
                ],
            }
        log = logger("agent")
        started = time.monotonic()
        try:
            log.info(
                "llm.request run_id=%s provider=%s model=%s purpose=xhs_evidence_analysis candidates=%d notes=%d",
                run_id,
                self.xhs_analyzer.provider.provider_name,
                self.xhs_analyzer.provider.model,
                len(candidates),
                len(notes),
            )
            analysis = await self.xhs_analyzer.analyze(goal, notes, candidates, top_k=3)
            result = dict(extracted)
            result.update(
                {
                    "models": analysis.models,
                    "summary": analysis.summary,
                    "analysis_source": "llm",
                    "candidate_count": analysis.candidate_count,
                }
            )
            evidence.add("xhs_models", "xhs_model_extract", result)
            trace = analysis.trace()
            trace["status"] = "ok"
            log.info(
                "llm.response run_id=%s status=ok purpose=xhs_evidence_analysis elapsed_ms=%d selected=%s",
                run_id,
                int((time.monotonic() - started) * 1000),
                compact(trace["selected_models"]),
            )
            return trace
        except Exception as exc:
            # 带引用的确定性频次排序继续作为安全降级方案。
            error = safe_error(exc)
            log.warning(
                "llm.response run_id=%s status=error purpose=xhs_evidence_analysis error_type=%s error=%s",
                run_id,
                type(exc).__name__,
                error,
            )
            return {
                "status": "fallback",
                "source": "mention_frequency",
                "error": error,
                "candidate_count": len(candidates),
                "selected_count": min(len(candidates), 3),
            }

    async def _verify_response(
        self,
        goal: Goal,
        evidence: EvidenceStore,
        draft: Answer,
        run_id: str,
        stage: str,
        persona: Optional[Dict[str, Any]] = None,
    ) -> tuple:
        """模型复核语义，确定性校验始终守住事实边界。"""
        report_progress("verifying")
        if self.response_verifier is None:
            verdict = self.verifier.check(draft, evidence)
            return draft, verdict, {
                "source": "rule_fallback",
                "decision": "accept" if verdict.passed else "reject",
                "issues": [issue.code for issue in verdict.issues],
            }
        log = logger("agent")
        started = time.monotonic()
        try:
            log.info(
                "llm.request run_id=%s provider=%s model=%s purpose=response_verification stage=%s",
                run_id,
                self.response_verifier.provider.provider_name,
                self.response_verifier.provider.model,
                stage,
            )
            review = await self.response_verifier.verify(
                goal, evidence, draft, stage, persona=persona
            )
            verified_draft = draft
            if review.decision == "rewrite" and review.revised_answer:
                verified_draft = Answer(
                    review.revised_answer,
                    timing_conclusion=draft.timing_conclusion,
                )
            accepted = review.decision in {"accept", "rewrite"}
            hard_verdict = self.verifier.check(verified_draft, evidence) if accepted else None
            if accepted and hard_verdict is not None and hard_verdict.passed and persona:
                consistency = _candidate_consistency_issues(
                    verified_draft.text, evidence, persona
                )
                if consistency:
                    hard_verdict = Verdict(passed=False, issues=consistency)
            passed = accepted and hard_verdict.passed
            issues = hard_verdict.issues if accepted else [
                Issue(
                    "LLM_RESPONSE_REJECTED",
                    "BLOCK",
                    "；".join(review.issues) or review.reason,
                )
            ]
            log.info(
                "llm.response run_id=%s status=ok purpose=response_verification stage=%s elapsed_ms=%d decision=%s",
                run_id,
                stage,
                int((time.monotonic() - started) * 1000),
                review.decision,
            )
            trace = review.trace()
            if accepted and not passed:
                trace.update(decision="reject", hard_gate_issues=[issue.code for issue in issues])
            return verified_draft, Verdict(passed=passed, issues=issues), trace
        except Exception as exc:
            error = safe_error(exc)
            log.warning(
                "llm.response run_id=%s status=error purpose=response_verification stage=%s elapsed_ms=%d error_type=%s error=%s",
                run_id,
                stage,
                int((time.monotonic() - started) * 1000),
                type(exc).__name__,
                error,
            )
            # 校验器的传输或结构错误无法说明草稿的事实质量。此时改用确定性校验器，
            # 既保留安全门控，也避免向用户报告错误的校验失败。
            fallback = self.verifier.check(draft, evidence)
            return draft, fallback, {
                "source": "rule_fallback_after_llm_error",
                "decision": "accept" if fallback.passed else "reject",
                "issues": [issue.code for issue in fallback.issues],
                "llm_error": error,
            }

    def readiness(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "status": "ready",
            "service": "evipick-agent",
            "data_source": self.data_source,
        }
        search_tool = self.registry.get(COMMERCE_SEARCH)
        owner = getattr(search_tool.handler, "__self__", None) if search_tool else None
        health_check = getattr(owner, "health", None)
        if callable(health_check):
            result.update(health_check())
        if self.monitor_store is not None:
            try:
                result["price_monitors"] = self.monitor_store.counts()
            except Exception:
                result["price_monitors"] = {"status": "unavailable"}
        return result

    def _jd_access_response(
        self,
        goal: Goal,
        run_id: str,
        started: float,
        llm_trace: Dict[str, Any],
        allowed: Optional[bool],
        input_phase: str,
    ) -> AgentResponse:
        if allowed is False:
            text = (
                "好的，本轮不会打开或访问京东。蚂蚁星球这次没有取得可用商品数据，"
                "因此本轮价格查询到这里停止；你也可以让我先只参考小红书公开笔记。"
            )
            stage = "jd_access_declined"
        else:
            text = (
                "蚂蚁星球免费接口暂时不可用，或者没有找到匹配商品。"
                "如果继续，我需要访问京东大陆站（www.jd.com）查询搜索页展示价。"
                "我会使用 EviPick 专用浏览器，不会操作你的日常浏览器；"
                "首次使用或登录态失效时，可能需要你登录京东。"
                "是否允许我打开京东？"
            )
            stage = "awaiting_jd_access_consent"
            llm_trace["clarification"] = "jd_access_consent_required"
        response = AgentResponse(
            run_id=run_id,
            intent=goal.intent,
            answer=text,
            verified=True,
            issues=[],
            trace={
                "data_source": self.data_source,
                "route": "permission_gate",
                "goal": _goal_trace(goal),
                "tools": [],
                "plan": [],
                "planner": {"source": "not_started", "action": "request_permission"},
                "agent_loop": [],
                "xhs_analysis": [],
                "execution_errors": {},
                "execution_error_details": {},
                "execution": {"skipped": True, "reason": "jd_access_permission"},
                "evidence": EvidenceStore().summary(),
                "llm": llm_trace,
                "conversation": {"input_phase": input_phase},
                "xhs_models": [],
                "workflow_stage": stage,
            },
        )
        logger("agent").info(
            "agent.decision run_id=%s action=%s elapsed_ms=%d",
            run_id,
            stage,
            int((time.monotonic() - started) * 1000),
        )
        return response

    def _xhs_login_response(
        self,
        goal: Goal,
        run_id: str,
        started: float,
        llm_trace: Dict[str, Any],
        allowed: Optional[bool],
        input_phase: str,
    ) -> AgentResponse:
        if allowed is False:
            text = (
                "好的，本轮不打开小红书登录二维码，也不会继续访问小红书。"
                "你可以改为直接查询商品价格，或稍后再授权登录。"
            )
            stage = "xhs_login_declined"
        else:
            text = (
                "小红书调研工具当前未登录。为了继续检索公开笔记，我需要打开一次登录二维码；"
                "你扫码并确认后，我会自动恢复刚才的搜索。是否允许我打开小红书登录二维码？"
            )
            stage = "awaiting_xhs_login_consent"
            llm_trace["clarification"] = "xhs_login_consent_required"
        response = AgentResponse(
            run_id=run_id,
            intent=goal.intent,
            answer=text,
            verified=True,
            issues=[],
            trace={
                "data_source": self.data_source,
                "route": "permission_gate",
                "goal": _goal_trace(goal),
                "tools": [],
                "plan": [],
                "planner": {"source": "not_started", "action": "request_permission"},
                "agent_loop": [],
                "xhs_analysis": [],
                "execution_errors": {},
                "execution_error_details": {},
                "execution": {"skipped": True, "reason": "xhs_login_permission"},
                "evidence": EvidenceStore().summary(),
                "llm": llm_trace,
                "conversation": {"input_phase": input_phase},
                "xhs_models": [],
                "workflow_stage": stage,
            },
        )
        logger("agent").info(
            "agent.decision run_id=%s action=%s elapsed_ms=%d",
            run_id,
            stage,
            int((time.monotonic() - started) * 1000),
        )
        return response

    async def run(
        self,
        message: str,
        conversation_context: Optional[Dict[str, Any]] = None,
    ) -> AgentResponse:
        report_progress("understanding")
        message = sanitize_text(message)
        run_id = uuid.uuid4().hex
        log = logger("agent")
        started = time.monotonic()
        log.info(
            "run.start run_id=%s data_source=%s llm_enabled=%s message_chars=%d",
            run_id,
            self.data_source,
            self.goal_enricher is not None,
            len(message),
        )
        log.debug("run.input run_id=%s message=%s", run_id, compact(message, 240))
        route = self.router.route(message)
        goal = parse_goal(message, route)
        context = conversation_context or {}
        memory_context, memory_trace = await self._recall_memories(
            context.get("user_id"),
            goal.category,
        )
        log.info(
            "router.result run_id=%s intent=%s mode=%s category=%s",
            run_id,
            route.intent.value,
            route.mode,
            goal.category or "-",
        )
        llm_trace: Dict[str, Any] = {
            "enabled": self.goal_enricher is not None,
            "memory": memory_trace,
        }
        if (
            context.get("phase") == "awaiting_platform_confirmation"
            and _is_platform_capability_question(message)
        ):
            source_platform = self.policy_router.source_platform(self.data_source)
            if source_platform:
                marketplace_id = (
                    os.environ.get("EBAY_MARKETPLACE_ID", "EBAY_US")
                    if source_platform == "ebay"
                    else None
                )
                platform_description = _platform_label(
                    source_platform, marketplace_id
                )
                product = goal.keyword or goal.category or "刚才的商品"
                lines = [
                    "当前这个运行实例的商品价格查询只启用了%s，其他价格平台没有启用。"
                    % platform_description,
                ]
                if self.registry.get("xhs_search_feeds") is not None:
                    lines.append(
                        "另外，在你同意后，我可以查询%s作为口碑证据；"
                        "它不是购买或价格平台。" % _feedback_source_label()
                    )
                lines.append(
                    "如果继续查询%s，请回复“用%s”；如果不查询，请回复“不用”。"
                    % (product, "eBay" if source_platform == "ebay" else "京东")
                )
                llm_trace["clarification"] = "platform_capabilities"
                log.info(
                    "agent.decision run_id=%s action=explain_platform_capabilities platform=%s",
                    run_id,
                    source_platform,
                )
                return AgentResponse(
                    run_id=run_id,
                    intent=goal.intent,
                    answer="\n\n".join(lines),
                    verified=True,
                    issues=[],
                    trace={
                        "data_source": self.data_source,
                        "route": "platform_confirmation",
                        "goal": _goal_trace(goal),
                        "tools": [],
                        "plan": [],
                        "planner": {"source": "not_started", "action": "clarify"},
                        "execution_errors": {},
                        "evidence": EvidenceStore().summary(),
                        "llm": llm_trace,
                        "proposed_platform": source_platform,
                        "workflow_stage": "awaiting_platform_confirmation",
                    },
                )
        llm_ready_for_planning = self.goal_enricher is not None
        proposed_intent = route.intent
        requirement_decision = "defer"
        requirement_question: Optional[str] = None
        if self.goal_enricher is not None:
            provider = self.goal_enricher.provider
            llm_trace.update({"provider": provider.provider_name, "model": provider.model})
            try:
                llm_started = time.monotonic()
                log.debug(
                    "llm.request run_id=%s provider=%s model=%s purpose=goal_enrichment",
                    run_id,
                    provider.provider_name,
                    provider.model,
                )
                enrichment = await self.goal_enricher.classify_and_enrich(
                    goal,
                    # 显式创建监控属于写操作，必须继续由规则门控；只读意图优先使用 LLM。
                    allow_intent_override=goal.intent != Intent.PRICE_MONITOR_SET,
                    marketplace_context={
                        "data_source": self.data_source,
                        "marketplace_id": (
                            os.environ.get("EBAY_MARKETPLACE_ID", "EBAY_US")
                            if self.data_source == "ebay_browse_api"
                            else None
                        ),
                        "search_language": (
                            "English" if self.data_source == "ebay_browse_api" else None
                        ),
                    },
                    memory_context=memory_context,
                )
                goal = enrichment.goal
                proposed_intent = enrichment.proposed_intent
                requirement_decision = enrichment.requirement_decision
                requirement_question = enrichment.clarification_question
                if enrichment.intent_applied:
                    route = self.policy_router.route(goal)
                    goal = replace(goal, max_steps=route.max_steps)
                llm_trace["goal_enriched"] = True
                llm_trace["goal_source"] = "llm"
                llm_trace.update(
                    {
                        "proposed_intent": enrichment.proposed_intent.value,
                        "confidence": enrichment.confidence,
                        "intent_applied": enrichment.intent_applied,
                        "selected_intent": goal.intent.value,
                        "requirement_decision": enrichment.requirement_decision,
                        "missing_dimension": enrichment.missing_dimension,
                        "requirement_reason": enrichment.decision_reason,
                    }
                )
                log.info(
                    "llm.response run_id=%s status=ok elapsed_ms=%d proposed_intent=%s confidence=%.2f intent_applied=%s selected_intent=%s category=%s keyword=%s requirement_decision=%s missing_dimension=%s",
                    run_id,
                    int((time.monotonic() - llm_started) * 1000),
                    enrichment.proposed_intent.value,
                    enrichment.confidence,
                    enrichment.intent_applied,
                    goal.intent.value,
                    goal.category or "-",
                    goal.keyword or "-",
                    enrichment.requirement_decision,
                    enrichment.missing_dimension or "-",
                )
            except Exception as exc:
                # 语义抽取是可选能力，规则解析是安全降级方案。
                llm_ready_for_planning = False
                safe_message = safe_error(exc)
                llm_trace.update(
                    {
                        "goal_enriched": False,
                        "goal_source": "rule_fallback",
                        "fallback": type(exc).__name__,
                        "error": safe_message,
                    }
                )
                log.warning(
                    "llm.response run_id=%s status=error error_type=%s http_status=%s error=%s",
                    run_id,
                    type(exc).__name__,
                    getattr(exc, "status_code", None) or "-",
                    safe_message,
                )
        goal = _apply_conversation_constraints(goal, conversation_context)
        source_platform = self.policy_router.source_platform(self.data_source)
        platform_confirmation = context.get("platform_confirmation")
        default_platform_notice: Optional[str] = None
        if (
            context.get("phase") == "awaiting_platform_confirmation"
            and platform_confirmation is False
        ):
            llm_trace["clarification"] = "platform_declined"
            return AgentResponse(
                run_id=run_id,
                intent=goal.intent,
                answer=(
                    "好的，本轮不会访问%s。当前没有启用其他商品价格源。"
                    % _platform_label(source_platform)
                ),
                verified=True,
                issues=[],
                trace={
                    "data_source": self.data_source,
                    "route": "platform_confirmation",
                    "goal": _goal_trace(goal),
                    "tools": [],
                    "plan": [],
                    "planner": {"source": "not_started", "action": "stop"},
                    "execution_errors": {},
                    "evidence": EvidenceStore().summary(),
                    "llm": llm_trace,
                    "workflow_stage": "platform_declined",
                },
            )
        if (
            not goal.platform
            and source_platform
            and goal.intent
            in {
                Intent.PRODUCT_RECOMMEND,
                Intent.PRICE_COMPARE,
                Intent.TIMING_ADVICE,
                Intent.PRICE_MONITOR_SET,
            }
        ):
            goal = replace(goal, platform=source_platform)
            llm_trace["platform_selection"] = "runtime_default"
            if source_platform == "ebay":
                marketplace_id = os.environ.get("EBAY_MARKETPLACE_ID", "EBAY_US")
                default_platform_notice = (
                    "当前京东商品源没有启动，本轮默认使用%s。"
                    % _platform_label(source_platform, marketplace_id)
                )
        if (
            context.get("phase") == "awaiting_commerce_confirmation"
            and context.get("commerce_confirmation") is True
            and isinstance(context.get("xhs_models"), list)
            and context.get("xhs_models")
        ):
            route = self.policy_router.route(replace(goal, intent=Intent.PRODUCT_RECOMMEND))
            goal = replace(
                goal,
                intent=Intent.PRODUCT_RECOMMEND,
                max_steps=route.max_steps,
            )
            proposed_intent = Intent.PRODUCT_RECOMMEND
            llm_trace["selected_intent"] = Intent.PRODUCT_RECOMMEND.value
            llm_trace["workflow_intent_override"] = "confirmed_xhs_models_to_commerce"
        platform_issue = self.policy_router.platform_issue(goal, self.data_source)
        if platform_issue and goal.intent != Intent.OPEN_ENDED:
            available = self.policy_router.source_platform(self.data_source) or "当前商品源"
            requested = goal.platform or "未指定平台"
            if platform_issue == "cross_platform_search_unavailable":
                text = (
                    "你要求进行跨平台查询，但当前运行实例一次只启用了一个商品源。"
                    "请指定 eBay 或京东，或先切换为支持多平台工具的运行配置。"
                )
            else:
                text = (
                    "你指定了 %s，但当前运行实例只启用了 %s。"
                    "如果愿意改用当前平台，请直接回复“用 %s”；"
                    "否则需要切换商品源后重试。我不会用其他平台的数据冒充结果。"
                    % (requested, available, available)
                )
            return AgentResponse(
                run_id=run_id,
                intent=goal.intent,
                answer=text,
                verified=True,
                issues=[],
                trace={
                    "data_source": self.data_source,
                    "route": "platform_policy",
                    "goal": _goal_trace(goal),
                    "tools": [],
                    "plan": [],
                    "planner": {"source": "policy", "action": "clarify"},
                    "execution_errors": {},
                    "evidence": EvidenceStore().summary(),
                    "llm": llm_trace,
                    "platform_issue": platform_issue,
                    "proposed_platform": (
                        available if available in {"ebay", "jd"} else None
                    ),
                    "workflow_stage": "awaiting_platform_confirmation",
                },
            )
        if (
            context.get("phase") == "awaiting_xhs_login_consent"
            and context.get("xhs_login_consent") is False
        ):
            return self._xhs_login_response(
                goal,
                run_id,
                started,
                llm_trace,
                False,
                str(context.get("phase", "idle")),
            )
        xhs_review_target = (conversation_context or {}).get("xhs_review_target")
        if isinstance(xhs_review_target, dict) and xhs_review_target.get("title"):
            target_title = str(xhs_review_target["title"]).strip()
            route = ROUTES[Intent.PRODUCT_RECOMMEND]
            goal = replace(
                goal,
                intent=Intent.PRODUCT_RECOMMEND,
                keyword=target_title,
                search_query=target_title,
                features=list(dict.fromkeys(goal.features + ["指定商品口碑复查"])),
                max_steps=route.max_steps,
            )
            proposed_intent = Intent.PRODUCT_RECOMMEND
            llm_trace["selected_intent"] = Intent.PRODUCT_RECOMMEND.value
            llm_trace["reference_resolved"] = True
        if (conversation_context or {}).get("unresolved_recommendation_reference"):
            llm_trace["clarification"] = "recommendation_reference_required"
            return AgentResponse(
                run_id=run_id,
                intent=Intent.PRODUCT_RECOMMEND,
                answer=(
                    "我还无法从当前会话中确定你说的具体候选。请把商品名称或京东链接发给我，"
                    "我再只针对这款查询小红书公开笔记。"
                ),
                verified=True,
                issues=[],
                trace={
                    "data_source": self.data_source,
                    "route": "reference_clarification",
                    "goal": _goal_trace(goal),
                    "tools": [],
                    "plan": [],
                    "planner": {"source": "not_started", "action": "clarify"},
                    "execution_errors": {},
                    "evidence": EvidenceStore().summary(),
                    "llm": llm_trace,
                    "recommendations": [],
                    "workflow_stage": "awaiting_recommendation_reference",
                },
            )
        if goal.intent == Intent.OPEN_ENDED and proposed_intent == Intent.OPEN_ENDED:
            evidence = EvidenceStore()
            reply_source = "deterministic_fallback"
            draft = self.reporter.conversation_fallback(message)
            if self.conversation_responder is not None and llm_ready_for_planning:
                response_started = time.monotonic()
                try:
                    reply = await self.conversation_responder.respond(
                        message,
                        history=(conversation_context or {}).get("history"),
                    )
                    draft = Answer(reply.text)
                    reply_source = "llm"
                    log.info(
                        "llm.response run_id=%s status=ok purpose=conversation_response elapsed_ms=%d",
                        run_id,
                        int((time.monotonic() - response_started) * 1000),
                    )
                except Exception as exc:
                    log.warning(
                        "llm.response run_id=%s status=error purpose=conversation_response error_type=%s error=%s",
                        run_id,
                        type(exc).__name__,
                        safe_error(exc),
                    )
            draft, verdict, response_verification = await self._verify_response(
                goal,
                evidence,
                draft,
                run_id,
                "conversation",
            )
            llm_trace["conversation_response"] = reply_source
            llm_trace["response_verification"] = response_verification
            response = AgentResponse(
                run_id=run_id,
                intent=Intent.OPEN_ENDED,
                answer=draft.text,
                verified=verdict.passed,
                issues=verdict.issues,
                trace={
                    "data_source": self.data_source,
                    "route": "conversation",
                    "goal": _goal_trace(goal),
                    "tools": [],
                    "plan": [],
                    "planner": {"source": "not_required", "action": "respond"},
                    "agent_loop": [],
                    "xhs_analysis": [],
                    "execution_errors": {},
                    "execution_error_details": {},
                    "execution": {"skipped": True, "reason": "non_shopping_conversation"},
                    "evidence": evidence.summary(),
                    "llm": llm_trace,
                    "conversation": {"input_phase": (conversation_context or {}).get("phase", "idle")},
                    "xhs_models": [],
                    "workflow_stage": "conversation_completed",
                },
            )
            log.info(
                "agent.decision run_id=%s action=conversation_response source=%s",
                run_id,
                reply_source,
            )
            log.info(
                "run.finish run_id=%s intent=open_ended verified=%s elapsed_ms=%d tools=[] evidence_steps=0 issues=%s",
                run_id,
                response.verified,
                int((time.monotonic() - started) * 1000),
                compact([issue.code for issue in response.issues]),
            )
            return response
        xhs_review_request = isinstance(context.get("xhs_review_target"), dict)
        xhs_consent = context.get("xhs_consent")
        stored_xhs_models = context.get("xhs_models")
        if not isinstance(stored_xhs_models, list):
            stored_xhs_models = []
        commerce_confirmation = context.get("commerce_confirmation")
        jd_access_consent = context.get("jd_access_consent")
        if (
            not goal.platform
            and platform_confirmation is True
            and context.get("proposed_platform") == source_platform
        ):
            goal = replace(goal, platform=source_platform)
        llm_agent_loop = bool(
            self.llm_planner is not None
            and llm_ready_for_planning
            and route.mode == "agent_loop"
        )
        clarification = None
        if not llm_agent_loop and not xhs_review_request:
            # 无模型模式保留保守的规则降级；启用 LLM 时由结构化语义判断决定是否追问。
            clarification = _product_clarification(goal, xhs_consent)
        if clarification:
            route = ROUTES[Intent.OPEN_ENDED]
            goal = replace(goal, intent=Intent.OPEN_ENDED, max_steps=route.max_steps)
            llm_trace["selected_intent"] = Intent.OPEN_ENDED.value
            llm_trace["clarification"] = clarification
            log.info(
                "router.clarify run_id=%s reason=%s",
                run_id,
                clarification,
            )
        requirement_clarification = bool(
            llm_agent_loop
            and requirement_decision == "clarify"
            and requirement_question
        )
        use_llm_planner = llm_agent_loop and not clarification and not requirement_clarification
        if requirement_clarification:
            planning = PlanningOutcome(
                Plan([]),
                "llm_goal",
                attempts=1,
                action="clarify",
                clarification_question=requirement_question,
            )
        elif use_llm_planner:
            planner_started = time.monotonic()
            log.debug(
                "llm.request run_id=%s provider=%s model=%s purpose=plan_generation tools=%s",
                run_id,
                self.llm_planner.provider.provider_name,
                self.llm_planner.provider.model,
                compact(route.tools),
            )
            try:
                report_progress("planning")
                planning = await self.llm_planner.create(
                    goal,
                    self.registry,
                    route.tools,
                    xhs_consent=xhs_consent,
                    xhs_models=stored_xhs_models,
                    commerce_confirmation=commerce_confirmation,
                    memory_context=memory_context,
                )
            except Exception as exc:
                safe_message = safe_error(exc)
                planning = PlanningOutcome(
                    self.planner.create(
                        goal,
                        xhs_consent=xhs_consent,
                        xhs_models=stored_xhs_models,
                        commerce_confirmation=commerce_confirmation,
                    ),
                    "template_fallback",
                    fallback_reason=type(exc).__name__,
                )
                llm_trace["planner_error"] = safe_message
                log.warning(
                    "llm.response run_id=%s status=error purpose=plan_generation error_type=%s error=%s",
                    run_id,
                    type(exc).__name__,
                    safe_message,
                )
            log.info(
                "llm.response run_id=%s status=%s purpose=plan_generation elapsed_ms=%d source=%s attempts=%d fallback=%s",
                run_id,
                "ok" if planning.source == "llm" else "fallback",
                int((time.monotonic() - planner_started) * 1000),
                planning.source,
                planning.attempts,
                planning.fallback_reason or "-",
            )
        else:
            planning = PlanningOutcome(
                self.planner.create(
                    goal,
                    xhs_consent=xhs_consent,
                    xhs_models=stored_xhs_models,
                    commerce_confirmation=commerce_confirmation,
                ),
                "workflow_template" if route.mode == "workflow" else "policy_template",
            )
        plan = planning.plan
        if jd_access_consent is True:
            allow_browser_fallback(plan)
            llm_trace["jd_access_strategy"] = "ant_planet_then_authorized_browser"
            log.info(
                "agent.decision run_id=%s action=authorize_jd_browser_fallback",
                run_id,
            )
        planner_clarification = planning.clarification_question if planning.action == "clarify" else None
        if planner_clarification:
            llm_trace["clarification"] = "planner_clarification"
        log.info(
            "planner.result run_id=%s tools=%s",
            run_id,
            compact([step.tool for step in plan.steps]),
        )
        violations = validate_plan(plan, self.registry, goal)
        if len(plan.steps) > self.max_tool_calls:
            violations.append(
                Violation(
                    "TOOL_CALL_BUDGET_EXCEEDED",
                    detail="planned=%d limit=%d" % (len(plan.steps), self.max_tool_calls),
                )
            )
        planned_commerce_searches = sum(
            step.tool in COMMERCE_SEARCH_TOOLS for step in plan.steps
        )
        if (
            _uses_jd_search_page(self.data_source)
            and planned_commerce_searches > self.max_commerce_searches
        ):
            violations.append(
                Violation(
                    "COMMERCE_SEARCH_BUDGET_EXCEEDED",
                    detail="planned=%d limit=%d"
                    % (planned_commerce_searches, self.max_commerce_searches),
                )
            )
        if violations:
            log.warning(
                "planner.reject run_id=%s violations=%s",
                run_id,
                compact([vars(item) for item in violations]),
            )
            return AgentResponse(
                run_id=run_id,
                intent=goal.intent,
                answer="执行计划未通过安全校验。",
                verified=False,
                issues=[],
                trace={
                    "plan_violations": [vars(item) for item in violations],
                    "planner": planning.trace(),
                    "llm": llm_trace,
                },
            )
        evidence = EvidenceStore.from_context(memory_context, stored_xhs_models)
        report_progress("researching")
        execution = await self.executor.execute(plan, run_id, evidence, goal=goal)
        if _execution_has_code(execution, "XHS_MCP_NOT_LOGGED_IN"):
            log.info(
                "agent.decision run_id=%s action=request_xhs_login_consent",
                run_id,
            )
            return self._xhs_login_response(
                goal,
                run_id,
                started,
                llm_trace,
                None,
                str(context.get("phase", "idle")),
            )
        if _execution_has_code(execution, "JD_BROWSER_CONSENT_REQUIRED"):
            llm_trace["jd_access_strategy"] = "ant_planet_failed_browser_consent_required"
            log.info(
                "agent.decision run_id=%s action=request_jd_browser_consent ant_planet_status=unavailable_or_empty",
                run_id,
            )
            return self._jd_access_response(
                goal,
                run_id,
                started,
                llm_trace,
                jd_access_consent,
                str(context.get("phase", "idle")),
            )
        commerce_search_budget_enabled = _uses_jd_search_page(self.data_source)
        loop_result = await run_agent_loop(
            run_id=run_id,
            goal=goal,
            plan=plan,
            planning=planning,
            execution=execution,
            evidence=evidence,
            route_tools=route.tools,
            registry=self.registry,
            executor=self.executor,
            llm_planner=self.llm_planner,
            decision_reviewer=self.decision_reviewer,
            use_llm_planner=use_llm_planner,
            xhs_consent=xhs_consent,
            stored_xhs_models=stored_xhs_models,
            commerce_confirmation=commerce_confirmation,
            jd_access_consent=jd_access_consent,
            memory_context=memory_context,
            max_review_rounds=self.max_review_rounds,
            max_agent_replans=self.max_agent_replans,
            max_tool_calls=self.max_tool_calls,
            max_commerce_searches=self.max_commerce_searches,
            commerce_search_budget_enabled=commerce_search_budget_enabled,
            analyze_xhs_evidence=self._analyze_xhs_evidence,
        )
        plan = loop_result.plan
        planning = loop_result.planning
        execution = loop_result.execution
        evidence = loop_result.evidence
        agent_loop_trace = loop_result.trace
        xhs_analysis_trace = loop_result.xhs_analysis_trace
        result_clarification = loop_result.clarification
        tool_calls_used = loop_result.tool_calls_used
        commerce_searches_used = loop_result.commerce_searches_used
        if result_clarification:
            llm_trace["clarification"] = "result_review"
        critical_errors = list(execution.critical_errors)
        xhs_errors = [
            step_id for step_id in ("xhs_search", "xhs_models") if step_id in execution.errors
        ]
        executed_tools = [step.tool for step in plan.steps]
        current_xhs_models = evidence.result_data("xhs_models").get("models", [])
        workflow_stage: Optional[str] = None
        answer_source = "deterministic_fallback"
        llm_answer_context: Optional[AnswerContext] = None
        persona_context = context.get("persona") if isinstance(context.get("persona"), dict) else None
        persona_payload: Optional[Dict[str, Any]] = None
        if persona_context and persona_context.get("persona_id"):
            persona_payload = await _persona_answer_payload(
                evidence,
                persona_context,
                goal,
                provider=self.llm_provider,
                agent_instructions=self.agent_instructions,
            )
        if clarification:
            draft = self.reporter.clarification(goal, clarification)
        elif planner_clarification:
            workflow_stage = "awaiting_planner_clarification"
            draft = Answer(planner_clarification)
            answer_source = "llm_planner"
        elif result_clarification:
            workflow_stage = "awaiting_result_clarification"
            draft = Answer(result_clarification)
            answer_source = "llm_reviewer"
        elif xhs_errors:
            draft = self.reporter.xhs_failure(execution.errors)
        elif any(
            tool in executed_tools
            for tool in ("xhs_model_extract", "xhs_product_review")
        ):
            ask_commerce = bool(current_xhs_models) and not xhs_review_request
            workflow_stage = (
                "xhs_review_completed"
                if xhs_review_request
                else ("awaiting_commerce_confirmation" if current_xhs_models else "xhs_completed")
            )
            draft = self.reporter.xhs_preview(current_xhs_models, ask_commerce=ask_commerce)
            llm_answer_context = AnswerContext(
                stage="xhs_preview",
                ask_commerce=ask_commerce,
            )
        elif stored_xhs_models and commerce_confirmation is not True:
            workflow_stage = "xhs_only_completed" if commerce_confirmation is False else "awaiting_commerce_confirmation"
            draft = self.reporter.xhs_preview(
                stored_xhs_models,
                ask_commerce=commerce_confirmation is not False,
            )
            llm_answer_context = AnswerContext(
                stage="xhs_preview",
                ask_commerce=commerce_confirmation is not False,
            )
        elif critical_errors:
            draft = self.reporter.execution_failure(execution.errors, self.data_source)
        else:
            if stored_xhs_models and commerce_confirmation is True:
                workflow_stage = "commerce_completed"
            draft = self.reporter.create(goal, evidence)
            llm_answer_context = AnswerContext(stage="final", persona=persona_payload)
        deterministic_draft = draft
        if (
            self.answer_reporter is not None
            and llm_ready_for_planning
            and llm_answer_context is not None
        ):
            answer_started = time.monotonic()
            try:
                log.debug(
                    "llm.request run_id=%s provider=%s model=%s purpose=answer_generation stage=%s",
                    run_id,
                    self.answer_reporter.provider.provider_name,
                    self.answer_reporter.provider.model,
                    llm_answer_context.stage,
                )
                report_progress("writing")
                draft = await self.answer_reporter.create(
                    goal,
                    evidence,
                    llm_answer_context,
                )
                answer_source = "llm"
                log.info(
                    "llm.response run_id=%s status=ok purpose=answer_generation elapsed_ms=%d stage=%s",
                    run_id,
                    int((time.monotonic() - answer_started) * 1000),
                    llm_answer_context.stage,
                )
            except Exception as exc:
                log.warning(
                    "llm.response run_id=%s status=error purpose=answer_generation error_type=%s error=%s",
                    run_id,
                    type(exc).__name__,
                    safe_error(exc),
                )
        if critical_errors or xhs_errors:
            verdict = Verdict(
                passed=False,
                issues=[
                    Issue(
                        "EXECUTION_FAILED",
                        "BLOCK",
                        ",".join(critical_errors + xhs_errors),
                    )
                ],
            )
            llm_trace["response_verification"] = {
                "source": "execution_gate",
                "decision": "reject",
                "issues": ["critical_tool_failure"],
            }
        else:
            verification_stage = (
                llm_answer_context.stage if llm_answer_context is not None else "workflow"
            )
            draft, verdict, response_verification = await self._verify_response(
                goal,
                evidence,
                draft,
                run_id,
                verification_stage,
                persona=persona_payload,
            )
            llm_trace["response_verification"] = response_verification
            if response_verification.get("decision") == "rewrite":
                answer_source = "llm_verifier_rewrite"
            elif not verdict.passed:
                fallback_verdict = self.verifier.check(deterministic_draft, evidence)
                if fallback_verdict.passed:
                    draft = deterministic_draft
                    verdict = fallback_verdict
                    response_verification = dict(response_verification)
                    response_verification["fallback"] = "deterministic_verified_answer"
                    llm_trace["response_verification"] = response_verification
                    answer_source = "deterministic_verified_fallback"
        if not verdict.passed and not (critical_errors or xhs_errors):
            # Never expose a rejected model draft, even if the first fallback
            # also fails. A safe failure message carries no product claims.
            safe_draft = self.reporter.raw_fallback(evidence)
            if self.verifier.check(safe_draft, evidence).passed:
                draft = safe_draft
            else:
                draft = Answer("本轮回答未能通过证据核验，暂时无法给出可靠结论。请补充具体商品或稍后重试。")
        if default_platform_notice:
            draft = Answer(default_platform_notice + "\n\n" + draft.text)
        response = AgentResponse(
            run_id=run_id,
            intent=goal.intent,
            answer=draft.text,
            verified=verdict.passed,
            issues=verdict.issues,
            trace={
                "data_source": self.data_source,
                "route": route.mode,
                "goal": _goal_trace(goal),
                "tools": [step.tool for step in plan.steps],
                "plan": [
                    {
                        "step_id": step.step_id,
                        "tool": step.tool,
                        "depends_on": step.depends_on,
                        "sub_question": step.sub_question,
                        "critical": step.critical,
                    }
                    for step in plan.steps
                ],
                "planner": planning.trace(),
                "agent_loop": agent_loop_trace,
                "agent_loop_budget": {
                    "max_review_rounds": self.max_review_rounds,
                    "max_replans": self.max_agent_replans,
                    "max_tool_calls": self.max_tool_calls,
                    "max_commerce_searches": self.max_commerce_searches,
                    "tool_calls_used": tool_calls_used,
                    "commerce_searches_used": commerce_searches_used,
                },
                "xhs_analysis": xhs_analysis_trace,
                "execution_errors": execution.errors,
                "execution_error_details": execution.error_details,
                "execution": {
                    "partial": execution.partial,
                    "executed_steps": execution.executed_steps,
                    "reused_steps": execution.reused_steps,
                },
                "evidence": evidence.summary(),
                "llm": llm_trace,
                "memory": {"recall": memory_trace},
                "conversation": {
                    "xhs_consent": xhs_consent,
                    "input_phase": context.get("phase", "idle"),
                },
                "xhs_models": current_xhs_models,
                "recommendations": _presented_recommendations(draft.text, evidence, goal),
                "workflow_stage": workflow_stage,
            },
        )
        response.trace["llm"]["answer_source"] = answer_source
        if persona_payload is not None:
            response.trace["persona"] = persona_payload
        log.info(
            "run.finish run_id=%s intent=%s verified=%s elapsed_ms=%d tools=%s evidence_steps=%d issues=%s",
            run_id,
            response.intent.value,
            response.verified,
            int((time.monotonic() - started) * 1000),
            compact([step.tool for step in plan.steps]),
            len(evidence.results),
            compact([issue.code for issue in response.issues]),
        )
        return response


def _feedback_source_label() -> str:
    source = os.environ.get("EVIPICK_FEEDBACK_SOURCE", "").strip().lower()
    if source == "zol":
        return "ZOL 中关村在线用户点评"
    if source == "zhihu":
        return "知乎问答"
    return "小红书公开笔记"


def _register_feedback_tools(registry: ToolRegistry) -> None:
    """口碑数据源：默认小红书 MCP；EVIPICK_FEEDBACK_SOURCE 可切换 zhihu / zol。"""
    source = os.environ.get("EVIPICK_FEEDBACK_SOURCE", "").strip().lower()
    if source == "zhihu":
        from .tools.zhihu import register_zhihu_tools

        register_zhihu_tools(registry)
    elif source == "zol":
        from .tools.zol import register_zol_tools

        register_zol_tools(registry)
    else:
        register_xhs_tools(registry)


def build_demo_agent() -> EviPickAgent:
    registry = build_mock_registry()
    _register_feedback_tools(registry)
    return EviPickAgent(registry, data_source="mock_jd")


def build_configured_agent() -> EviPickAgent:
    """使用 EVIPICK_LLM_* 和模型服务专用密钥变量构建智能体。"""
    load_dotenv()
    registry = build_mock_registry()
    _register_feedback_tools(registry)
    return EviPickAgent(
        registry,
        llm_provider=create_provider(load_llm_config()),
        data_source="mock_jd",
    )


def build_runtime_agent(
    use_llm: bool = False,
    use_mock: bool = False,
    jd_source: Optional[str] = None,
) -> EviPickAgent:
    load_dotenv()
    source = "mock" if use_mock else (
        jd_source
        or os.environ.get("EVIPICK_COMMERCE_SOURCE")
        or os.environ.get("EVIPICK_JD_SOURCE", "hybrid")
    )
    source = source.strip().lower()
    builders = {
        "mock": (build_mock_registry, "mock_jd"),
        "ebay": (build_ebay_registry, "ebay_browse_api"),
        "browser": (build_jd_browser_registry, "ant_planet_with_jd_browser_fallback"),
        "hybrid": (
            build_jd_hybrid_registry,
            "ant_planet_with_union_auxiliary_and_jd_browser_fallback",
        ),
    }
    if source not in builders:
        raise ValueError("EVIPICK_COMMERCE_SOURCE must be ebay, hybrid, browser or mock")
    if source == "hybrid" and not all(
        os.environ.get(name, "").strip()
        for name in ("JD_UNION_APP_KEY", "JD_UNION_SECRET_KEY", "JD_UNION_SITE_ID")
    ):
        source = "browser"
    registry_builder, data_source = builders[source]
    registry = registry_builder()
    _register_feedback_tools(registry)
    provider = create_provider(load_llm_config()) if use_llm else None
    mysql_url = os.environ.get("EVIPICK_MYSQL_URL", "").strip()
    memory_repository = None
    if mysql_url:
        from .storage.mysql import MySQLMemoryRepository

        memory_repository = MySQLMemoryRepository(mysql_url)
    provider_name = getattr(provider, "provider_name", "disabled")
    model_name = getattr(provider, "model", "-")
    logger("startup").info(
        "runtime.ready data_source=%s llm_enabled=%s provider=%s model=%s tools=%d ant_planet_primary=%s",
        data_source,
        provider is not None,
        provider_name,
        model_name,
        len(registry.names()),
        bool(os.environ.get("HAOJINGKE_API_KEY", "").strip()),
    )
    return EviPickAgent(
        registry,
        llm_provider=provider,
        data_source=data_source,
        memory_repository=memory_repository,
    )


def _product_clarification(goal: Goal, xhs_consent: Optional[bool]) -> Optional[str]:
    if goal.intent != Intent.PRODUCT_RECOMMEND or not goal.keyword:
        return None
    if extract_jd_sku(str(goal.raw_text)):
        return None
    text = str(goal.raw_text).lower()
    budget_unbounded = any(
        phrase in text
        for phrase in ("预算不限", "不限预算", "价格不限", "无上限预算", "不设预算")
    )
    missing_budget = goal.budget_max_cents is None and not budget_unbounded
    short_ambiguous_product = (
        len(str(goal.keyword).strip()) <= 2
        and not goal.features
        and not any(character.isdigit() for character in str(goal.keyword))
    )
    if missing_budget:
        return "shopping_budget_required"
    if xhs_consent is None and _is_computer_request(goal) and _needs_xhs_choice(str(goal.raw_text)):
        return "xhs_consent_required"
    if short_ambiguous_product and xhs_consent is None:
        if _is_computer_request(goal):
            return "shopping_profile_and_xhs_consent"
        return "shopping_preference_required"
    return None


def _platform_label(platform: Optional[str], marketplace_id: Optional[str] = None) -> str:
    if platform == "ebay":
        return "eBay（%s）" % (marketplace_id or "当前站点")
    if platform == "jd":
        return "京东大陆站"
    return "当前商品源"


def _is_platform_capability_question(text: str) -> bool:
    first_message = text.split("\n", 1)[0].strip().lower()
    return bool(
        re.search(
            r"(?:还|目前|现在|除了.*)?(?:能|可以|支持|可)?(?:查询|查|搜|看)?"
            r"(?:哪些|什么|哪里|哪儿)(?:平台|地方|渠道)?|"
            r"(?:有哪些|有什么)(?:可用)?(?:平台|商品源|渠道)",
            first_message,
        )
    )


def _apply_conversation_constraints(
    goal: Goal,
    conversation_context: Optional[Dict[str, Any]],
) -> Goal:
    """当当前消息是追问时恢复结构化约束。

    LLM 可以合理地把“茅台酒”归一化到“白酒”品类，但该品类不能替换用户范围
    更窄的搜索关键词。
    """
    context = conversation_context or {}
    if not context.get("preserve_product_context"):
        return goal
    shopping = context.get("shopping_context")
    if not isinstance(shopping, dict):
        return goal
    prior_category = shopping.get("category")
    prior_keyword = shopping.get("keyword")
    prior_search_query = shopping.get("search_query")
    keyword = goal.keyword
    if isinstance(prior_keyword, str) and prior_keyword.strip():
        # 仅当当前轮次没有明确切换商品时，ConversationManager 才会设置
        # preserve_product_context。即使 LLM 把“直接查询京东”误判成新关键词，
        # 也应保留已经确认的商品。
        keyword = prior_keyword.strip()
    search_query = goal.search_query
    if isinstance(prior_search_query, str) and prior_search_query.strip():
        search_query = prior_search_query.strip()
    category = goal.category
    if isinstance(prior_category, str) and prior_category.strip():
        category = prior_category.strip()
    features = list(goal.features)
    prior_features = shopping.get("features")
    if isinstance(prior_features, list):
        features = list(
            dict.fromkeys(
                [item for item in prior_features + features if isinstance(item, str)]
            )
        )[:20]
    return replace(
        goal,
        category=category,
        keyword=keyword,
        search_query=search_query,
        platform=goal.platform or shopping.get("platform"),
        currency=goal.currency or shopping.get("currency"),
        budget_min_cents=(
            goal.budget_min_cents
            if goal.budget_min_cents is not None
            else shopping.get("budget_min_cents")
        ),
        budget_max_cents=(
            goal.budget_max_cents
            if goal.budget_max_cents is not None
            else shopping.get("budget_max_cents")
        ),
        features=features,
    )


def _needs_xhs_choice(text: str) -> bool:
    return any(
        phrase in text.lower()
        for phrase in (
            "不知道", "不清楚", "不确定", "没想好", "不太懂", "你帮我选",
            "都可以", "没要求", "随便",
        )
    )


def _uses_jd_search_page(data_source: str) -> bool:
    return data_source in {
        "jd_browser_playwright",
        "jd_search_page_with_union_auxiliary",
        "jd_union_api_with_browser_fallback",
        "ant_planet_with_jd_browser_fallback",
        "ant_planet_with_union_auxiliary_and_jd_browser_fallback",
    }


def _is_computer_request(goal: Goal) -> bool:
    text = "%s %s %s" % (goal.category or "", goal.keyword or "", goal.raw_text)
    return any(
        phrase in text.lower()
        for phrase in ("电脑", "笔记本", "游戏本", "轻薄本", "台式机", "工作站", "macbook")
    )


def _candidate_consistency_issues(
    draft_text: str, evidence: EvidenceStore, persona: Optional[Dict[str, Any]]
) -> List[Issue]:
    """阶段7候选一致性校验：角色回答只能推荐排序后的候选，不得提及其它商品。"""
    ranked = persona.get("ranked") if isinstance(persona, dict) else None
    if not isinstance(ranked, list) or not ranked:
        return []
    text = (draft_text or "").lower()
    ranked_skus = {
        str(entry.get("sku_id"))
        for entry in ranked
        if isinstance(entry, dict) and entry.get("sku_id")
    }
    ranked_titles = [
        str(entry.get("title") or "").strip().lower()
        for entry in ranked
        if isinstance(entry, dict) and entry.get("title")
    ]
    issues: List[Issue] = []
    if ranked_titles and not any(title in text for title in ranked_titles):
        issues.append(
            Issue("CANDIDATE_MISMATCH", "BLOCK", "回答未提到角色排序后的推荐商品")
        )
    for record in evidence.results.values():
        data = record.get("data", {})
        if record.get("tool") not in COMMERCE_SEARCH_TOOLS or not isinstance(data, dict):
            continue
        for item in data.get("items", []):
            if not isinstance(item, dict):
                continue
            sku = str(item.get("sku_id") or "")
            title = str(item.get("title") or "").strip().lower()
            if not sku or sku in ranked_skus or len(title) < 6:
                continue
            if title in text:
                issues.append(
                    Issue(
                        "OFF_CANDIDATE_PRODUCT",
                        "BLOCK",
                        f"回答提到了不在角色推荐候选中的商品: {item.get('title')}",
                    )
                )
    return issues


async def _persona_answer_payload(
    evidence: EvidenceStore,
    persona_context: Dict[str, Any],
    goal: Goal,
    provider: Any = None,
    agent_instructions: str = "",
) -> Optional[Dict[str, Any]]:
    """构建角色化回答上下文：补全角色人设与权重，并按角色权重重排候选。"""
    persona_id = str(persona_context.get("persona_id") or "").strip()
    if not persona_id:
        return None
    payload: Dict[str, Any] = dict(persona_context)
    try:
        from .persona_ranking import get_persona, recommend_for_persona

        persona = get_persona(persona_id)
    except Exception:  # noqa: BLE001 - 未知角色不阻断回答
        return payload
    payload.setdefault("name", persona.name)
    payload.setdefault("tagline", persona.tagline)
    payload.setdefault("catchphrase", persona.catchphrase)
    payload["weights"] = dict(persona.weights)

    items: list = []
    details: Dict[str, Dict[str, Any]] = {}
    seen = set()
    for record in evidence.results.values():
        tool = record.get("tool")
        data = record.get("data", {})
        if tool in COMMERCE_SEARCH_TOOLS:
            for item in data.get("items", []) if isinstance(data, dict) else []:
                if isinstance(item, dict) and item.get("sku_id"):
                    sku = str(item["sku_id"])
                    if sku not in seen:
                        seen.add(sku)
                        items.append(item)
        elif tool == COMMERCE_OFFER_DETAILS and isinstance(data, dict):
            if isinstance(data.get("details"), dict):
                for sku, info in data["details"].items():
                    if isinstance(info, dict):
                        details[str(sku)] = info
    if not items:
        return payload
    llm_scores: Optional[Dict[str, Dict[str, float]]] = None
    if provider is not None:
        try:
            from .llm.persona_scorer import LLMPersonaScorer
            from .product_cache import get_default_product_cache

            scorer = LLMPersonaScorer(
                provider,
                agent_instructions=agent_instructions,
                cache=get_default_product_cache(),
            )
            llm_scores = await scorer.score(items, details=details) or None
        except Exception:  # noqa: BLE001 - 打分失败回退中性分
            llm_scores = None
    try:
        ranking = recommend_for_persona(
            persona,
            items,
            details=details,
            llm_scores=llm_scores,
            budget_max_cents=goal.budget_max_cents,
            top_n=3,
        )
    except Exception:  # noqa: BLE001 - 排序失败时保留角色人设，不阻断回答
        return payload
    payload["ranked"] = [
        {
            "rank": entry.get("rank"),
            "sku_id": entry.get("sku_id"),
            "title": entry.get("title"),
            "score": entry.get("score"),
        }
        for entry in ranking.get("recommendations", [])
    ]
    payload["pool_count"] = ranking.get("pool", {}).get("count")
    payload["llm_scored"] = bool(llm_scores)
    return payload


def _presented_recommendations(
    answer_text: str, evidence: EvidenceStore, goal: Optional[Goal] = None
) -> list:
    # Project tool evidence into the UI contract; do not discard prices already
    # obtained from commerce tools or attempt to extract them from generated text.
    quotes = {}
    details_by_sku = {}
    for record in evidence.results.values():
        if record.get("tool") != COMMERCE_OFFER_DETAILS:
            continue
        data = record.get("data", {})
        if not isinstance(data, dict) or not isinstance(data.get("prices"), dict):
            continue
        for sku_id, info in data["prices"].items():
            if isinstance(info, dict):
                quotes[str(sku_id)] = (info, data)
        if isinstance(data.get("details"), dict):
            for sku_id, info in data["details"].items():
                if isinstance(info, dict):
                    details_by_sku[str(sku_id)] = info

    candidates = []
    for record in evidence.results.values():
        if record.get("tool") not in COMMERCE_SEARCH_TOOLS:
            continue
        data = record.get("data", {})
        for item in data.get("items", []) if isinstance(data, dict) else []:
            if not isinstance(item, dict) or not item.get("title"):
                continue
            if not filter_search_result({"items":[item]},goal)["items"]:
                continue
            references = [item.get("material_url"), item.get("source_url"), item.get("title")]
            positions = [answer_text.find(str(value)) for value in references if value]
            positions = [position for position in positions if position >= 0]
            if positions:
                candidates.append((min(positions), item, data))
    if not candidates:
        return []
    ordered = sorted(candidates, key=lambda entry: entry[0])
    result = []
    seen = set()
    for _, item, search_data in ordered:
        sku_id = str(item.get("sku_id") or "")
        identity = sku_id or str(item.get("title"))
        if identity in seen:
            continue
        seen.add(identity)
        details, details_data = quotes.get(sku_id, ({}, {}))
        detail_price = details.get("current_price_cents")
        has_detail_price = (
            isinstance(detail_price, int)
            and not isinstance(detail_price, bool)
            and detail_price >= 0
        )
        quote = details if has_detail_price else item
        quote_data = details_data if has_detail_price else search_data
        currency = (
            quote.get("currency") or quote_data.get("currency")
            or item.get("currency") or search_data.get("currency")
        )
        detail_info = details_by_sku.get(sku_id, {})
        projected = {
            "rank": len(result) + 1,
            "sku_id": sku_id or None,
            "title": str(item.get("title")),
            "material_url": item.get("material_url") or item.get("source_url"),
            "currency": currency,
            "condition": item.get("condition"),
            "img_url": item.get("img_url"),
            "shop_name": item.get("shop_name"),
            "brand": detail_info.get("brand") or item.get("brand"),
            "color": detail_info.get("color") or item.get("color"),
            "aspects": detail_info.get("aspects") or item.get("aspects") or {},
            "source": item.get("source") or item.get("price_source") or search_data.get("source"),
            "price_scope": quote.get("price_scope") or quote_data.get("price_scope") or search_data.get("price_scope"),
            "observed_at": quote.get("observed_at") or quote_data.get("observed_at"),
            "shipping_currency": quote.get("shipping_currency"),
        }
        for field in ("current_price_cents", "original_price_cents", "shipping_cost_cents"):
            value = quote.get(field)
            projected[field] = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
        result.append(
            projected
        )
        if len(result) >= 3:
            break
    return result


def _execution_has_code(execution: Any, expected: str) -> bool:
    return any(
        detail.get("code") == expected
        for detail in execution.error_details.values()
        if isinstance(detail, dict)
    )


def _goal_trace(goal: Goal) -> Dict[str, Any]:
    return {
        "category": goal.category,
        "keyword": goal.keyword,
        "search_query": goal.search_query,
        "platform": goal.platform,
        "currency": goal.currency,
        "action_type": goal.action_type,
        "budget_min_cents": goal.budget_min_cents,
        "budget_max_cents": goal.budget_max_cents,
        "target_price_cents": goal.target_price_cents,
        "features": goal.features,
    }


def _memory_prompt_view(memory: MemoryRecord) -> Dict[str, Any]:
    structured = memory.structured_value if isinstance(memory.structured_value, dict) else {}
    return {
        "memory_id": memory.memory_id,
        "memory_type": memory.memory_type,
        "category": memory.category,
        "attribute_name": memory.attribute_name,
        "content": sanitize_text(memory.content)[:500],
        "value": sanitize_text(str(structured.get("value") or ""))[:200] or None,
        "polarity": memory.polarity,
        "confidence": round(float(memory.confidence), 4),
    }


def _bounded_int(
    explicit: Optional[int],
    configured: Optional[str],
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    raw: Any = explicit if explicit is not None else configured
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        value = default
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("agent loop budget must be an integer: %r" % raw) from exc
    if value < minimum or value > maximum:
        raise ValueError(
            "agent loop budget must be between %d and %d: %d"
            % (minimum, maximum, value)
        )
    return value
