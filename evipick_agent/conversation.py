from __future__ import annotations

import re
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from .agent import EviPickAgent
from .concurrency import acquire_thread_lock
from .principal import current_user_id, current_write_guard
from .models import AgentResponse, Goal, Intent
from .relevance import filter_search_result
from .observability import logger, sanitize_text
from .router import extract_budget, extract_category, is_budget_only
from .storage.session import SessionRepository


class SessionNotFoundError(KeyError):
    pass


class SessionAccessDeniedError(PermissionError):
    pass


@dataclass
class ConversationTurn:
    turn_id: int
    user: str
    assistant: str
    intent: str
    created_at: str


@dataclass
class ConversationSession:
    session_id: str
    user_id: Optional[str]
    created_at: str
    updated_at: str
    turns: List[ConversationTurn] = field(default_factory=list)
    category: Optional[str] = None
    keyword: Optional[str] = None
    search_query: Optional[str] = None
    platform: Optional[str] = None
    currency: Optional[str] = None
    budget_min_cents: Optional[int] = None
    budget_max_cents: Optional[int] = None
    features: List[str] = field(default_factory=list)
    last_recommendations: List[Dict[str, Any]] = field(default_factory=list)
    awaiting_clarification: bool = False
    xhs_consent: Optional[bool] = None
    awaiting_xhs_consent: bool = False
    xhs_login_consent: Optional[bool] = None
    awaiting_xhs_login_consent: bool = False
    xhs_models: List[Dict[str, Any]] = field(default_factory=list)
    proposed_platform: Optional[str] = None
    platform_confirmation: Optional[bool] = None
    awaiting_platform_confirmation: bool = False
    awaiting_commerce_confirmation: bool = False
    commerce_confirmation: Optional[bool] = None
    jd_access_consent: Optional[bool] = None
    awaiting_jd_access_consent: bool = False
    phase: str = "idle"
    persona_profile: Dict[str, Any] = field(default_factory=dict)
    active_persona_id: Optional[str] = None
    persona_candidates: List[Dict[str, Any]] = field(default_factory=list)
    persona_pending_message: Optional[str] = None
    persona_awaiting_selection: bool = False
    persona_awaiting_cold_start: bool = False
    deleted: bool = False
    # HTTP 服务器会在不同线程和事件循环中处理各个请求，因此此锁不能绑定事件循环；
    # 异步等待时使用非阻塞获取，取消请求不会留下占用锁的后台线程。
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def transition(self, phase: str) -> None:
        allowed = {
            "idle",
            "awaiting_clarification",
            "awaiting_xhs_consent",
            "awaiting_xhs_login_consent",
            "awaiting_platform_confirmation",
            "awaiting_commerce_confirmation",
            "awaiting_jd_access_consent",
        }
        if phase not in allowed:
            raise ValueError("unknown conversation phase: %s" % phase)
        self.phase = phase
        self.awaiting_clarification = phase != "idle"
        self.awaiting_xhs_consent = phase == "awaiting_xhs_consent"
        self.awaiting_xhs_login_consent = phase == "awaiting_xhs_login_consent"
        self.awaiting_platform_confirmation = phase == "awaiting_platform_confirmation"
        self.awaiting_commerce_confirmation = phase == "awaiting_commerce_confirmation"
        self.awaiting_jd_access_consent = phase == "awaiting_jd_access_consent"

    @property
    def awaiting_jd_confirmation(self) -> bool:
        """已弃用的兼容视图，请使用 awaiting_commerce_confirmation。"""
        return self.awaiting_commerce_confirmation

    @awaiting_jd_confirmation.setter
    def awaiting_jd_confirmation(self, value: bool) -> None:
        self.awaiting_commerce_confirmation = value

    @property
    def jd_confirmation(self) -> Optional[bool]:
        """已弃用的兼容视图，请使用 commerce_confirmation。"""
        return self.commerce_confirmation

    @jd_confirmation.setter
    def jd_confirmation(self, value: Optional[bool]) -> None:
        self.commerce_confirmation = value


@dataclass
class ConversationResult:
    session_id: str
    turn_id: int
    response: AgentResponse


class ConversationManager:
    def __init__(
        self,
        agent: EviPickAgent,
        max_turns: int = 30,
        max_sessions: int = 1000,
        session_ttl_seconds: int = 24 * 60 * 60,
        repository: Optional[SessionRepository] = None,
    ) -> None:
        self.agent = agent
        self.max_turns = max(1, int(max_turns))
        self.max_sessions = max(1, int(max_sessions))
        self.session_ttl_seconds = max(60, int(session_ttl_seconds))
        self.repository = repository
        self._sessions: Dict[str, ConversationSession] = {}
        self._sessions_lock = threading.Lock()
        self._deleted_session_ids = set()
        if self.repository is not None:
            self.repository.initialize()

    def create_session(self, user_id: Optional[str] = None) -> ConversationSession:
        now = _now()
        session = ConversationSession(uuid.uuid4().hex, user_id, now, now)
        with self._sessions_lock:
            self._prune_sessions_locked(datetime.now())
            self._evict_for_capacity_locked()
            self._sessions[session.session_id] = session
        self._save_session(session)
        return session

    def get_session(
        self, session_id: str, user_id: Optional[str] = None
    ) -> ConversationSession:
        with self._sessions_lock:
            self._prune_sessions_locked(datetime.now())
            if session_id in self._deleted_session_ids:
                raise SessionNotFoundError(session_id)
            session = self._sessions.get(session_id)
        if session is None and self.repository is not None:
            record = self.repository.load(session_id)
            if record is not None:
                if _record_expired(record):
                    self.repository.delete(session_id)
                else:
                    restored = _session_from_record(record)
                    with self._sessions_lock:
                        # Deletion wins over a cache miss that read an older database snapshot.
                        if session_id in self._deleted_session_ids:
                            raise SessionNotFoundError(session_id)
                        # Concurrent cache misses must share one session and lock.
                        session = self._sessions.get(session_id)
                        if session is None:
                            session = restored
                            self._evict_for_capacity_locked()
                            self._sessions[session.session_id] = session
        if session is None:
            raise SessionNotFoundError(session_id)
        if user_id is not None and session.user_id != user_id:
            raise SessionAccessDeniedError(session_id)
        return session

    def delete_session(self, session_id: str, user_id: Optional[str] = None) -> bool:
        try:
            session = self.get_session(session_id, user_id)
        except SessionNotFoundError:
            return False
        # Serialize deletion with cache insertion and persistence. A running turn
        # retains its object but can never save or write memories after deletion.
        with self._sessions_lock:
            if self.repository is not None:
                self.repository.delete(session_id)
            session.deleted = True
            self._deleted_session_ids.add(session_id)
            self._sessions.pop(session_id, None)
        return True

    @contextmanager
    def _write_guard(self, session: ConversationSession):
        with self._sessions_lock:
            if session.deleted:
                raise SessionNotFoundError(session.session_id)
            yield

    def _save_session(self, session: ConversationSession) -> None:
        with self._sessions_lock:
            if session.deleted:
                raise SessionNotFoundError(session.session_id)
            if self.repository is not None:
                self.repository.save(_session_record(session, self.session_ttl_seconds))

    def _prune_sessions_locked(self, now: datetime) -> None:
        cutoff = now - timedelta(seconds=self.session_ttl_seconds)
        expired = [
            session_id
            for session_id, session in self._sessions.items()
            if not session.lock.locked() and _parse_time(session.updated_at) < cutoff
        ]
        for session_id in expired:
            self._sessions.pop(session_id, None)

    def _evict_for_capacity_locked(self) -> None:
        overflow = len(self._sessions) - self.max_sessions + 1
        if overflow <= 0:
            return
        candidates = sorted(
            (
                session
                for session in self._sessions.values()
                if not session.lock.locked()
            ),
            key=lambda session: session.updated_at,
        )
        for session in candidates[:overflow]:
            self._sessions.pop(session.session_id, None)

    def should_launch_jd_login(self, session_id: Optional[str], message: str) -> bool:
        if not session_id or self.agent.data_source == "mock_jd":
            return False
        session = self.get_session(session_id)
        return bool(
            session.awaiting_jd_access_consent
            and _extract_jd_access_consent(message, True) is True
        )

    def should_launch_xhs_login(self, session_id: Optional[str], message: str) -> bool:
        if not session_id:
            return False
        session = self.get_session(session_id)
        return bool(
            session.awaiting_xhs_login_consent
            and _extract_xhs_login_consent(message, True) is True
        )

    async def chat(
        self,
        message: str,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        persona: Optional[Dict[str, Any]] = None,
    ) -> ConversationResult:
        clean_message = sanitize_text(message).strip()
        if not clean_message:
            raise ValueError("message must not be empty")
        if len(clean_message) > 10000:
            raise ValueError("message must not exceed 10000 characters")
        session = (
            self.get_session(session_id, user_id=user_id)
            if session_id
            else self.create_session(user_id=user_id)
        )
        log = logger("conversation")
        await acquire_thread_lock(session.lock)
        principal_token = current_user_id.set(session.user_id or "")
        guard_token = current_write_guard.set(lambda: self._write_guard(session))
        try:
            if session.deleted:
                raise SessionNotFoundError(session.session_id)
            next_turn_id = session.turns[-1].turn_id + 1 if session.turns else 1
            log.info(
                "turn.start session_id=%s turn_id=%d phase=%s message_chars=%d",
                session.session_id,
                next_turn_id,
                session.phase,
                len(clean_message),
            )
            platform_confirmation = _extract_platform_confirmation(
                clean_message,
                session.awaiting_platform_confirmation,
                session.proposed_platform,
            )
            if platform_confirmation is not None:
                session.platform_confirmation = platform_confirmation
                if platform_confirmation and session.proposed_platform:
                    session.platform = session.proposed_platform
            consent = (
                None
                if session.awaiting_commerce_confirmation and session.xhs_models
                else _extract_xhs_consent(
                    clean_message, session.awaiting_xhs_consent
                )
            )
            if consent is not None:
                session.xhs_consent = consent
            xhs_login_decision = _extract_xhs_login_consent(
                clean_message, session.awaiting_xhs_login_consent
            )
            if xhs_login_decision is not None:
                session.xhs_login_consent = xhs_login_decision
            commerce_confirmation = _extract_commerce_confirmation(
                clean_message, session.awaiting_commerce_confirmation
            )
            if commerce_confirmation is not None:
                session.commerce_confirmation = commerce_confirmation
            jd_access_decision = _extract_jd_access_consent(
                clean_message, session.awaiting_jd_access_consent
            )
            if jd_access_decision is not None:
                session.jd_access_consent = jd_access_decision
            effective_message = self._with_context(clean_message, session)
            referenced_item = _resolve_recommendation_reference(
                clean_message, session.last_recommendations
            )
            unresolved_reference = bool(
                ("小红书" in clean_message or "红薯" in clean_message)
                and _has_recommendation_reference(clean_message)
                and referenced_item is None
            )
            if referenced_item:
                effective_message += (
                    "\n对话上下文：用户指代的候选商品是%s；请只围绕这款商品处理。"
                    % referenced_item.get("title", "")
                )
            response = await self.agent.run(
                effective_message,
                conversation_context={
                    "user_id": session.user_id,
                    "session_id": session.session_id,
                    "turn_id": next_turn_id,
                    "xhs_consent": session.xhs_consent,
                    "awaiting_xhs_consent": session.awaiting_xhs_consent,
                    "xhs_login_consent": session.xhs_login_consent,
                    "awaiting_xhs_login_consent": session.awaiting_xhs_login_consent,
                    "xhs_models": session.xhs_models,
                    "platform_confirmation": session.platform_confirmation,
                    "proposed_platform": session.proposed_platform,
                    "commerce_confirmation": session.commerce_confirmation,
                    "jd_access_consent": session.jd_access_consent,
                    "phase": session.phase,
                    "preserve_product_context": (
                        "对话上下文：之前讨论的商品是" in effective_message
                    ),
                    "shopping_context": {
                        "category": session.category,
                        "keyword": session.keyword,
                        "search_query": session.search_query,
                        "platform": session.platform,
                        "currency": session.currency,
                        "budget_min_cents": session.budget_min_cents,
                        "budget_max_cents": session.budget_max_cents,
                        "features": list(session.features),
                    },
                    "xhs_review_target": referenced_item,
                    "unresolved_recommendation_reference": unresolved_reference,
                    "persona": persona,
                    "history": [
                        {"user": turn.user, "assistant": turn.assistant}
                        for turn in session.turns[-6:]
                    ],
                },
            )
            turn_id = session.turns[-1].turn_id + 1 if session.turns else 1
            now = _now()
            session.turns.append(
                ConversationTurn(
                    turn_id=turn_id,
                    user=clean_message,
                    assistant=response.answer,
                    intent=response.intent.value,
                    created_at=now,
                )
            )
            if len(session.turns) > self.max_turns:
                session.turns = session.turns[-self.max_turns :]
            session.updated_at = now
            self._update_context(session, response, effective_message)
            self._save_session(session)
            memory_writer = getattr(self.agent, "remember_turn", None)
            if callable(memory_writer) and not session.deleted:
                memory_write = await memory_writer(
                    session.user_id,
                    session.session_id,
                    turn_id,
                    clean_message,
                    response,
                )
                recall_trace = (
                    response.trace.get("llm", {}).get("memory", {})
                    if isinstance(response.trace, dict)
                    else {}
                )
                response.trace["memory"] = {
                    "recall": recall_trace,
                    "write": memory_write,
                }
            log.info(
                "turn.finish session_id=%s turn_id=%d intent=%s verified=%s phase=%s",
                session.session_id,
                turn_id,
                response.intent.value,
                response.verified,
                session.phase,
            )
            return ConversationResult(session.session_id, turn_id, response)
        except Exception as exc:
            log.warning(
                "turn.finish session_id=%s turn_id=%d status=error error_type=%s",
                session.session_id,
                locals().get("next_turn_id", 0),
                type(exc).__name__,
            )
            raise
        finally:
            current_write_guard.reset(guard_token)
            current_user_id.reset(principal_token)
            session.lock.release()

    def session_summary(self, session_id: str, user_id: Optional[str] = None) -> Dict[str, object]:
        session = self.get_session(session_id, user_id)
        return {
            "session_id": session.session_id,
            "user_id": session.user_id,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "context": {
                "category": session.category,
                "keyword": session.keyword,
                "search_query": session.search_query,
                "platform": session.platform,
                "currency": session.currency,
                "budget_min_cents": session.budget_min_cents,
                "budget_max_cents": session.budget_max_cents,
                "features": session.features,
                "last_recommendations": session.last_recommendations,
                "awaiting_clarification": session.awaiting_clarification,
                "xhs_consent": session.xhs_consent,
                "awaiting_xhs_consent": session.awaiting_xhs_consent,
                "xhs_login_consent": session.xhs_login_consent,
                "awaiting_xhs_login_consent": session.awaiting_xhs_login_consent,
                "xhs_models": session.xhs_models,
                "proposed_platform": session.proposed_platform,
                "platform_confirmation": session.platform_confirmation,
                "awaiting_platform_confirmation": session.awaiting_platform_confirmation,
                "awaiting_commerce_confirmation": session.awaiting_commerce_confirmation,
                "commerce_confirmation": session.commerce_confirmation,
                "jd_access_consent": session.jd_access_consent,
                "awaiting_jd_access_consent": session.awaiting_jd_access_consent,
                "phase": session.phase,
            },
            "turns": [vars(turn) for turn in session.turns],
        }

    def _with_context(self, message: str, session: ConversationSession) -> str:
        if not session.turns or not (session.keyword or session.category):
            return message
        if _is_standalone_social_message(message):
            return message
        current_category = extract_category(message)
        contextual_action = _is_contextual_shopping_action(message) or is_budget_only(message)
        if contextual_action:
            current_category = None
        if (
            session.awaiting_clarification
            and session.category
            and not _is_explicit_product_switch(message)
        ):
            # "游戏，1w"是在补充电脑用途和预算，不是改买名为“游戏”的商品。
            current_category = None
        if _is_uncertain_reply(message) or (
            session.awaiting_commerce_confirmation
            and _extract_commerce_confirmation(message, True) is not None
        ):
            current_category = None
        if (
            session.awaiting_platform_confirmation
            and _extract_platform_confirmation(
                message, True, session.proposed_platform
            )
            is not None
        ):
            current_category = None
        if (
            session.awaiting_jd_access_consent
            and _extract_jd_access_consent(message, True) is not None
        ):
            current_category = None
        if (
            session.awaiting_xhs_login_consent
            and _extract_xhs_login_consent(message, True) is not None
        ):
            current_category = None
        category_refinement = bool(current_category and current_category != session.category)
        if (
            not _looks_like_followup(message)
            and not category_refinement
            and not session.awaiting_clarification
            and not contextual_action
        ):
            return message
        parts = [message]
        if not current_category:
            product = session.keyword or session.category
            parts.append(
                "对话上下文：之前讨论的商品是%s。该商品描述是精确需求，不要扩大品类。"
                % product
            )
        _, current_budget_max = extract_budget(message)
        if current_budget_max is None and session.budget_max_cents is not None:
            amount = format(session.budget_max_cents / 100, "g")
            budget_text = (amount + "元") if session.currency in {None,"CNY"} else (amount + " " + session.currency)
            parts.append("对话上下文：预算%s以内。" % budget_text)
        if session.features:
            parts.append("之前关注的特征包括%s。" % "、".join(session.features[:10]))
        route = self.agent.router.route(message)
        if route.intent == Intent.OPEN_ENDED:
            parts.append("这是对上一轮选品结果的继续追问，请继续推荐或解释。")
        return "\n".join(parts)

    @staticmethod
    def _update_context(
        session: ConversationSession, response: AgentResponse, effective_message: str
    ) -> None:
        goal = response.trace.get("goal", {})
        workflow_stage = response.trace.get("workflow_stage")
        previous_category = session.category
        category = goal.get("category") or extract_category(effective_message)
        if isinstance(category, str) and _is_contextual_shopping_action(category):
            category = previous_category
        if isinstance(category, str) and category:
            session.category = category
        keyword = goal.get("keyword")
        if isinstance(keyword, str) and _is_contextual_shopping_action(keyword):
            keyword = session.keyword or previous_category
        if isinstance(keyword, str) and keyword.strip():
            keyword = keyword.strip()
            switched_category = bool(
                previous_category and category and category != previous_category
            )
            broadened_to_category = bool(
                session.keyword
                and keyword == category
                and session.keyword != previous_category
            )
            if switched_category or not broadened_to_category:
                session.keyword = keyword
        search_query = goal.get("search_query")
        if isinstance(search_query, str) and search_query.strip():
            session.search_query = search_query.strip()
        platform = goal.get("platform")
        if (
            platform in {"ebay", "jd", "xhs", "all"}
            and workflow_stage != "awaiting_platform_confirmation"
        ):
            session.platform = platform
        currency = goal.get("currency")
        if isinstance(currency, str) and len(currency.strip()) == 3:
            session.currency = currency.strip().upper()
        for field_name in ("budget_min_cents", "budget_max_cents"):
            value = goal.get(field_name)
            if isinstance(value, int):
                setattr(session, field_name, value)
        features = goal.get("features")
        if isinstance(features, list):
            session.features = list(
                dict.fromkeys(session.features + [item for item in features if isinstance(item, str)])
            )[:20]
        recommendations = response.trace.get("recommendations")
        if previous_category and category and category != previous_category:
            session.last_recommendations = []
        if isinstance(recommendations, list) and (
            recommendations or any(
                tool in {"commerce_search", "commerce_search_models"}
                for tool in response.trace.get("tools", [])
            )
        ):
            session.last_recommendations = [
                item for item in recommendations if isinstance(item, dict)
            ][:10]
        llm = response.trace.get("llm", {})
        awaiting_clarification = (
            isinstance(llm, dict)
            and llm.get("clarification") in {
                "shopping_details_required",
                "shopping_budget_required",
                "shopping_preference_required",
                "shopping_profile_and_xhs_consent",
                "xhs_consent_required",
                "result_review",
                "planner_clarification",
            }
        )
        awaiting_xhs_consent = (
            isinstance(llm, dict)
            and llm.get("clarification") in {
                "shopping_profile_and_xhs_consent",
                "xhs_consent_required",
            }
        )
        xhs_models = response.trace.get("xhs_models")
        if isinstance(xhs_models, list) and xhs_models:
            session.xhs_models = [item for item in xhs_models if isinstance(item, dict)][:3]
        awaiting_platform_confirmation = workflow_stage == "awaiting_platform_confirmation"
        if awaiting_platform_confirmation:
            proposed_platform = response.trace.get("proposed_platform")
            session.proposed_platform = (
                proposed_platform
                if proposed_platform in {"ebay", "jd"}
                else None
            )
            session.platform_confirmation = None
        if (
            workflow_stage == "awaiting_commerce_confirmation"
            and "xhs_model_extract" in response.trace.get("tools", [])
        ):
            session.commerce_confirmation = None
        awaiting_commerce_confirmation = workflow_stage == "awaiting_commerce_confirmation"
        awaiting_jd_access_consent = workflow_stage == "awaiting_jd_access_consent"
        awaiting_xhs_login_consent = workflow_stage == "awaiting_xhs_login_consent"
        next_phase = "idle"
        if awaiting_platform_confirmation:
            next_phase = "awaiting_platform_confirmation"
        elif workflow_stage == "platform_declined":
            session.proposed_platform = None
            session.platform_confirmation = None
            next_phase = "idle"
        elif awaiting_xhs_login_consent:
            session.xhs_login_consent = None
            next_phase = "awaiting_xhs_login_consent"
        elif workflow_stage == "xhs_login_declined":
            session.xhs_login_consent = None
            next_phase = "idle"
        elif awaiting_jd_access_consent:
            next_phase = "awaiting_jd_access_consent"
        elif workflow_stage == "jd_access_declined":
            next_phase = "idle"
        elif awaiting_commerce_confirmation:
            next_phase = "awaiting_commerce_confirmation"
        elif workflow_stage in {"commerce_completed", "xhs_only_completed", "xhs_review_completed"}:
            session.xhs_models = []
            session.xhs_consent = None
            session.commerce_confirmation = None
            next_phase = "idle"
        elif awaiting_xhs_consent:
            next_phase = "awaiting_xhs_consent"
        elif awaiting_clarification:
            next_phase = "awaiting_clarification"
        else:
            next_phase = "idle"
        if session.awaiting_xhs_login_consent and next_phase != "awaiting_xhs_login_consent":
            session.xhs_login_consent = None
        if (
            session.awaiting_platform_confirmation
            and next_phase != "awaiting_platform_confirmation"
        ):
            session.proposed_platform = None
            session.platform_confirmation = None
        session.transition(next_phase)


def _extract_platform_confirmation(
    message: str,
    awaiting: bool,
    proposed_platform: Optional[str],
) -> Optional[bool]:
    if not awaiting:
        return None
    text = message.strip().lower()
    if re.search(
        r"不(?:可以|同意|行|用|要|需要|查|看)|拒绝|先不|暂时不|换个平台|别查",
        text,
    ):
        return False
    platform_terms = {
        "ebay": ("ebay", "eby", "易贝"),
        "jd": ("京东", "jd"),
    }
    alternative_terms = {
        "ebay": ("京东", "jd"),
        "jd": ("ebay", "eby", "易贝"),
    }
    if any(
        term in text for term in alternative_terms.get(proposed_platform or "", ())
    ):
        return None
    terms = platform_terms.get(proposed_platform or "", ())
    if any(term in text for term in terms):
        return True
    if re.search(r"可以|同意|好的?|行|就用|继续|没问题|确认", text):
        return True
    return None


def _extract_xhs_consent(message: str, awaiting: bool) -> Optional[bool]:
    text = message.strip().lower()
    explicit_xhs = "小红书" in text or "红薯" in text
    direct_jd = bool(re.search(r"直接.*(?:京东|查价)|(?:京东).*(?:直接|查询|搜索|查)", text))
    negative = bool(re.search(r"不(?:用|要|需要|搜|查|看)|别(?:搜|查|看)|直接(?:查|看).*京东", text))
    positive = bool(re.search(r"可以|需要|同意|好(?:的|啊)?|行|搜(?:一下)?|查(?:一下)?|看(?:一下)?", text))
    if explicit_xhs and negative:
        return False
    if direct_jd:
        return False
    if explicit_xhs and positive:
        return True
    if awaiting and negative:
        return False
    if awaiting and positive:
        return True
    return None


def _extract_xhs_login_consent(message: str, awaiting: bool) -> Optional[bool]:
    if not awaiting:
        return None
    text = message.strip().lower()
    if re.search(r"不(?:允许|同意|要|用|打开|登录)|拒绝|先不|暂时不|别打开", text):
        return False
    if re.search(r"允许|同意|可以|好的?|行|打开|登录|继续|没问题", text):
        return True
    return None


def _extract_commerce_confirmation(message: str, awaiting: bool) -> Optional[bool]:
    if not awaiting:
        return None
    text = message.strip().lower()
    if re.search(r"不(?:用|要|需要|查|看)|先不|暂时不|不用(?:京东|ebay|易贝)", text):
        return False
    if re.search(r"京东|ebay|易贝|商品源|查价|价格|继续|可以|好的?|行|去查|查一下|看一下", text):
        return True
    return None


def _extract_jd_access_consent(message: str, awaiting: bool) -> Optional[bool]:
    if not awaiting:
        return None
    text = message.strip().lower()
    if re.search(r"不(?:允许|同意|要|用|打开|访问)|拒绝|先不|暂时不|别打开", text):
        return False
    if re.search(r"允许|同意|可以|好的?|行|打开|访问|继续|没问题", text):
        return True
    return None


def _looks_like_followup(message: str) -> bool:
    return bool(
        re.search(
            r"这款|这个|那个|第[一二三123]个|它|现在|再|换|便宜|贵|对比|为什么|还有|呢|刚才|上面",
            message,
            re.IGNORECASE,
        )
    )


def _is_contextual_shopping_action(message: str) -> bool:
    normalized = "".join(message.lower().strip().split()).strip("，。！？!?~～")
    return bool(
        re.fullmatch(
            r"(?:那|那就|就)?(?:直接)?(?:请)?(?:帮我|给我)?"
            r"(?:推荐|查询|搜索|查|看看|看|继续推荐|继续查询)"
            r"(?:一下|下)?(?:京东)?(?:吧|呢|即可|就行)?",
            normalized,
        )
    )


def _is_standalone_social_message(message: str) -> bool:
    normalized = "".join(message.lower().strip().split()).strip("，。！？!?~～")
    if normalized in {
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
        "你是谁",
        "你能做什么",
    }:
        return True
    return bool(re.search(r"天气|讲个笑话|聊聊天|什么意思$", normalized))


def _is_uncertain_reply(message: str) -> bool:
    return any(
        phrase in message.lower()
        for phrase in (
            "不知道", "不清楚", "不确定", "没想好", "不太懂", "你帮我选",
            "都可以", "没要求", "随便",
        )
    )


def _is_explicit_product_switch(message: str) -> bool:
    return bool(
        re.search(
            r"(?:改|换)(?:成|买|看)|重新(?:买|选)|不买.*(?:买|看)|想买|要买|买个|买台",
            message,
            re.IGNORECASE,
        )
    )


def _resolve_recommendation_reference(
    message: str, recommendations: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    if not recommendations:
        return None
    text = message.lower()
    ordinal_patterns = [
        (0, r"第(?:一|1)款|第(?:一|1)个|首款"),
        (1, r"第(?:二|2)款|第(?:二|2)个"),
        (2, r"第(?:三|3)款|第(?:三|3)个"),
    ]
    for index, pattern in ordinal_patterns:
        if re.search(pattern, text) and index < len(recommendations):
            return dict(recommendations[index])
    if re.search(r"这款|这个|它", text) and len(recommendations) == 1:
        return dict(recommendations[0])
    return None


def _has_recommendation_reference(message: str) -> bool:
    return bool(
        re.search(
            r"第(?:一|二|三|1|2|3)(?:款|个)|首款|这款|这个|它",
            message.lower(),
        )
    )


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _parse_time(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return datetime.min


def _record_expired(record: Dict[str, Any]) -> bool:
    expires_at = record.get("expires_at")
    return bool(expires_at and _parse_time(str(expires_at)) <= datetime.now())


def _session_record(
    session: ConversationSession, ttl_seconds: int
) -> Dict[str, Any]:
    return {
        "session_id": session.session_id,
        "user_id": session.user_id,
        "phase": session.phase,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "expires_at": (
            _parse_time(session.updated_at) + timedelta(seconds=ttl_seconds)
        ).isoformat(timespec="seconds"),
        "context": {
            "category": session.category,
            "keyword": session.keyword,
            "search_query": session.search_query,
            "platform": session.platform,
            "currency": session.currency,
            "budget_min_cents": session.budget_min_cents,
            "budget_max_cents": session.budget_max_cents,
            "features": session.features,
            "last_recommendations": session.last_recommendations,
            "xhs_consent": session.xhs_consent,
            "xhs_login_consent": session.xhs_login_consent,
            "xhs_models": session.xhs_models,
            "proposed_platform": session.proposed_platform,
            "platform_confirmation": session.platform_confirmation,
            "commerce_confirmation": session.commerce_confirmation,
            "jd_access_consent": session.jd_access_consent,
            "persona": {
                "profile": session.persona_profile,
                "active_persona_id": session.active_persona_id,
                "candidates": session.persona_candidates,
                "pending_message": session.persona_pending_message,
                "awaiting_selection": session.persona_awaiting_selection,
                "awaiting_cold_start": session.persona_awaiting_cold_start,
            },
        },
        "turns": [vars(turn) for turn in session.turns],
    }


def _session_from_record(record: Dict[str, Any]) -> ConversationSession:
    context = record.get("context") if isinstance(record.get("context"), dict) else {}
    turns = []
    for item in record.get("turns", []):
        if not isinstance(item, dict):
            continue
        turns.append(
            ConversationTurn(
                turn_id=int(item.get("turn_id", len(turns) + 1)),
                user=str(item.get("user", "")),
                assistant=str(item.get("assistant", "")),
                intent=str(item.get("intent", Intent.OPEN_ENDED.value)),
                created_at=str(item.get("created_at", "")),
            )
        )
    persona = context.get("persona") if isinstance(context.get("persona"), dict) else {}
    session = ConversationSession(
        session_id=str(record["session_id"]),
        user_id=(str(record["user_id"]) if record.get("user_id") else None),
        created_at=str(record.get("created_at") or _now()),
        updated_at=str(record.get("updated_at") or _now()),
        turns=turns,
        category=context.get("category"),
        keyword=context.get("keyword"),
        search_query=context.get("search_query"),
        platform=context.get("platform"),
        currency=context.get("currency"),
        budget_min_cents=context.get("budget_min_cents"),
        budget_max_cents=context.get("budget_max_cents"),
        features=[
            value for value in context.get("features", []) if isinstance(value, str)
        ][:20],
        last_recommendations=[
            value
            for value in context.get("last_recommendations", [])
            if isinstance(value, dict)
        ][:10],
        xhs_consent=context.get("xhs_consent"),
        xhs_login_consent=context.get("xhs_login_consent"),
        xhs_models=[
            value for value in context.get("xhs_models", []) if isinstance(value, dict)
        ][:3],
        proposed_platform=context.get("proposed_platform"),
        platform_confirmation=context.get("platform_confirmation"),
        commerce_confirmation=context.get(
            "commerce_confirmation", context.get("jd_confirmation")
        ),
        jd_access_consent=context.get("jd_access_consent"),
        persona_profile=(
            dict(persona.get("profile"))
            if isinstance(persona.get("profile"), dict)
            else {}
        ),
        active_persona_id=persona.get("active_persona_id"),
        persona_candidates=[
            value for value in persona.get("candidates", []) if isinstance(value, dict)
        ][:5],
        persona_pending_message=persona.get("pending_message"),
        persona_awaiting_selection=bool(persona.get("awaiting_selection")),
        persona_awaiting_cold_start=bool(persona.get("awaiting_cold_start")),
    )
    phase = str(record.get("phase") or "idle")
    if phase == "awaiting_jd_confirmation":
        phase = "awaiting_commerce_confirmation"
    try:
        session.transition(phase)
    except ValueError:
        session.transition("idle")
    # Discard unrelated cards saved by older versions before using references.
    restored_goal = Goal("", Intent.PRODUCT_RECOMMEND, category=session.category,
                         keyword=session.keyword, search_query=session.search_query)
    session.last_recommendations = filter_search_result({"items":session.last_recommendations}, restored_goal)["items"]
    return session
