"""角色化对话流程：在 ConversationManager 之上编排"选角色 → 角色排序推荐"。

流程（对应 PRD 阶段 4/5/6）：
1. 用户提出需求 → 更新画像（偏好词 / 品类 / 预算）→ 冷启动判断
2. 画像不足 → 弹 1-2 道冷启动问题（不调 Agent）
3. 画像足够 → match_personas 推 Top 5 角色卡片（不展示匹配理由）
4. 用户选 1 个角色 → 以原需求调用底层 Agent 取证 → 按角色权重对候选重排 → 前 3 款
5. 后续对话沿用 active persona；随时可换角色

约束：角色只改排序，不改候选集合和事实；价格/链接仍来自底层证据。
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .conversation import (
    ConversationManager,
    ConversationResult,
    ConversationSession,
    ConversationTurn,
)
from .evidence import EvidenceStore
from .models import AgentResponse, Intent
from .observability import sanitize_text
from .persona_matching import (
    COLD_START_QUESTIONS,
    TAG_MAP,
    UserProfile,
    apply_events,
    apply_tag_selection,
    apply_text,
    infer_price_sensitivity,
    match_personas,
    needs_cold_start_questions,
)
from .persona_ranking import get_persona, list_personas, recommend_for_persona
from .router import extract_budget

_BUDGET_OPTION_LABELS = {
    "千元内": "high",
    "1-3千": "medium",
    "3-5千": "medium",
    "5千以上": "low",
}
_AUTO_PICK_PHRASES = ("你帮我选", "你选", "随便", "第一个", "第1个", "就第一个")


@dataclass
class PersonaState:
    profile: UserProfile = field(default_factory=UserProfile)
    active_persona_id: Optional[str] = None
    awaiting_selection: bool = False
    awaiting_cold_start: bool = False
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    pending_message: Optional[str] = None


def parse_persona_selection(
    message: str, candidates: List[Dict[str, Any]]
) -> Optional[str]:
    """解析用户选角回复：序号（1-5）、角色名/ID、"你帮我选"。"""
    if not candidates:
        return None
    text = str(message or "").strip()
    if not text:
        return None
    if any(phrase in text for phrase in _AUTO_PICK_PHRASES):
        return str(candidates[0]["persona_id"])
    lowered = text.lower()
    for index, entry in enumerate(candidates, 1):
        if text == str(index) or ("选" + str(index)) in text or ("第%d" % index) in text:
            return str(entry["persona_id"])
    for entry in candidates:
        name = str(entry.get("name") or "")
        persona_id = str(entry.get("persona_id") or "")
        if (name and name in text) or (persona_id and persona_id in lowered):
            return persona_id
    return None


def parse_tag_answers(message: str) -> Dict[str, Any]:
    """解析冷启动回答：标签 → 倾向，预算选项 → 价格敏感度。"""
    text = str(message or "")
    tags = [label for label in TAG_MAP if label in text]
    price_sensitivity = None
    for label, level in _BUDGET_OPTION_LABELS.items():
        if label in text:
            price_sensitivity = level
            break
    return {"tags": tags, "price_sensitivity": price_sensitivity}


def format_cold_start_questions() -> str:
    lines = ["为了给你推荐合适的带货博主，先问两个小问题（直接回复即可）："]
    for index, question in enumerate(COLD_START_QUESTIONS, 1):
        options = " / ".join(option["label"] for option in question["options"])
        lines.append("%d. %s  %s" % (index, question["question"], options))
    return "\n".join(lines)


def format_persona_cards(candidates: List[Dict[str, Any]]) -> str:
    lines = ["按你的需求，为你挑了这 5 位带货博主（回复序号或名字选择一位）："]
    for index, entry in enumerate(candidates, 1):
        categories = "/".join(entry.get("categories") or [])
        lines.append(
            "%d. %s — %s（擅长：%s）口头禅：%s"
            % (
                index,
                entry.get("name"),
                entry.get("tagline"),
                categories or "全品类",
                entry.get("catchphrase") or "",
            )
        )
    return "\n".join(lines)


def _price_text(item: Dict[str, Any]) -> str:
    cents = item.get("current_price_cents")
    if not isinstance(cents, int) or isinstance(cents, bool) or cents < 0:
        return "价格待确认"
    currency = str(item.get("currency") or "USD").upper()
    return "%s %.2f" % (currency, cents / 100.0)


class PersonaFlow:
    """对话层角色化编排器：包一层 ConversationManager，不改动其原有行为。"""

    def __init__(self, manager: ConversationManager, metrics: Any = None) -> None:
        self.manager = manager
        self.metrics = metrics
        self._states: Dict[str, PersonaState] = {}
        self._states_lock = threading.Lock()

    def _record(
        self,
        event_type: str,
        session_id: Optional[str] = None,
        persona_id: Optional[str] = None,
        **meta: Any,
    ) -> None:
        if self.metrics is None:
            return
        try:
            self.metrics.record(event_type, session_id, persona_id, meta or None)
        except Exception:  # noqa: BLE001 - 埋点失败不阻断对话
            return

    def rate_trust(self, session_id: str, score: float) -> None:
        """记录用户对本次角色推荐的主观信任评分（1-5）。"""
        self._record("persona_trust_rated", session_id, score=score)

    def __getattr__(self, name: str) -> Any:
        # 未覆盖的会话管理接口（session_summary / delete_session 等）透传给底层 manager
        return getattr(self.manager, name)

    def _state(self, session: ConversationSession) -> PersonaState:
        with self._states_lock:
            state = self._states.get(session.session_id)
            if state is None:
                state = self._state_from_session(session)
                self._states[session.session_id] = state
            return state

    def get_state(self, session_id: str) -> PersonaState:
        return self._state(self.manager.get_session(session_id))

    @staticmethod
    def _state_from_session(session: ConversationSession) -> PersonaState:
        raw = session.persona_profile if isinstance(session.persona_profile, dict) else {}
        profile = UserProfile(
            tendency=dict(raw.get("tendency") or {}),
            category=raw.get("category"),
            price_sensitivity=raw.get("price_sensitivity"),
            selected_persona_id=raw.get("selected_persona_id"),
            category_scores=dict(raw.get("category_scores") or {}),
        )
        return PersonaState(
            profile=profile,
            active_persona_id=session.active_persona_id,
            awaiting_selection=session.persona_awaiting_selection,
            awaiting_cold_start=session.persona_awaiting_cold_start,
            candidates=list(session.persona_candidates),
            pending_message=session.persona_pending_message,
        )

    def _persist(self, session: ConversationSession, state: PersonaState) -> None:
        """把角色状态写回会话并持久化（MySQL 会话仓库启用时随会话落库）。"""
        session.persona_profile = {
            "tendency": dict(state.profile.tendency),
            "category": state.profile.category,
            "price_sensitivity": state.profile.price_sensitivity,
            "selected_persona_id": state.profile.selected_persona_id,
            "category_scores": dict(state.profile.category_scores),
        }
        session.active_persona_id = state.active_persona_id
        session.persona_candidates = list(state.candidates)
        session.persona_pending_message = state.pending_message
        session.persona_awaiting_selection = state.awaiting_selection
        session.persona_awaiting_cold_start = state.awaiting_cold_start
        self.manager._save_session(session)

    async def chat(
        self,
        message: str,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> ConversationResult:
        clean_message = sanitize_text(message).strip()
        if not clean_message:
            raise ValueError("message must not be empty")
        if len(clean_message) > 10000:
            raise ValueError("message must not exceed 10000 characters")
        if session_id is None:
            session = self.manager.create_session(user_id=user_id)
        else:
            session = self.manager.get_session(session_id, user_id=user_id)
        state = self._state(session)

        # 1. 冷启动兜底题回答
        if state.awaiting_cold_start:
            parsed = parse_tag_answers(clean_message)
            if parsed["tags"]:
                apply_tag_selection(state.profile, parsed["tags"])
            if parsed["price_sensitivity"]:
                state.profile.price_sensitivity = parsed["price_sensitivity"]
            if not parsed["tags"] and not parsed["price_sensitivity"]:
                apply_text(state.profile, clean_message)
            state.awaiting_cold_start = False
            self._persist(session, state)

        # 2. 等待选角色
        if state.awaiting_selection and state.candidates:
            selected = parse_persona_selection(clean_message, state.candidates)
            if selected:
                previous = state.profile.selected_persona_id
                state.active_persona_id = selected
                state.awaiting_selection = False
                apply_events(state.profile, [{"type": "select_persona", "persona_id": selected}])
                self._record("persona_selected", session.session_id, selected)
                if previous == selected:
                    self._record("persona_reselected", session.session_id, selected)
                need = state.pending_message or clean_message
                state.pending_message = None
                self._persist(session, state)
                result = await self.manager.chat(
                    need,
                    session.session_id,
                    user_id=user_id,
                    persona=self._persona_payload(selected),
                )
                return self._apply_persona(result, state)
            # 没选到：把这条消息当作新需求/补充重新匹配
            apply_text(state.profile, clean_message)
            self._apply_budget(state.profile, clean_message)
            return self._present_personas(session, state, clean_message)

        # 3. 已有角色：先看是否要换角色，否则直接走底层对话再按角色重排
        if state.active_persona_id:
            switch_target = self._parse_switch_request(clean_message)
            if switch_target == "__present__":
                return self._present_personas(session, state, clean_message)
            if switch_target:
                state.active_persona_id = switch_target
                apply_events(
                    state.profile, [{"type": "select_persona", "persona_id": switch_target}]
                )
                self._record("persona_switched", session.session_id, switch_target)
                self._persist(session, state)
                need = session.turns[-1].user if session.turns else clean_message
                result = await self.manager.chat(
                    need,
                    session.session_id,
                    user_id=user_id,
                    persona=self._persona_payload(switch_target),
                )
                return self._apply_persona(result, state)
            apply_text(state.profile, clean_message)
            self._persist(session, state)
            result = await self.manager.chat(
                clean_message,
                session.session_id,
                user_id=user_id,
                persona=self._persona_payload(state.active_persona_id),
            )
            return self._apply_persona(result, state)

        # 4. 首次需求：构建画像 → 冷启动判断 / 推 Top 5
        apply_text(state.profile, clean_message)
        self._apply_budget(state.profile, clean_message)
        if needs_cold_start_questions(state.profile, clean_message):
            state.awaiting_cold_start = True
            state.pending_message = clean_message
            self._persist(session, state)
            return self._canned(
                session, clean_message, format_cold_start_questions(), "awaiting_persona_cold_start"
            )
        return self._present_personas(session, state, clean_message)

    @staticmethod
    def _parse_switch_request(message: str) -> Optional[str]:
        """已有角色时的换角请求：'换个博主' → '__present__'；直接点名角色 → persona_id。"""
        text = str(message or "").strip()
        if not text:
            return None
        for phrase in ("换个博主", "换博主", "换个角色", "换角色", "换个人", "换个主播"):
            if phrase in text:
                return "__present__"
        if len(text) <= 12:
            lowered = text.lower()
            for persona in list_personas():
                if persona.name in text or persona.persona_id in lowered:
                    return persona.persona_id
        return None

    @staticmethod
    def _apply_budget(profile: UserProfile, message: str) -> None:
        _, budget_max = extract_budget(message)
        if budget_max is not None:
            profile.price_sensitivity = infer_price_sensitivity(
                budget_max, profile.category
            )

    def _present_personas(
        self, session: ConversationSession, state: PersonaState, message: str
    ) -> ConversationResult:
        matches = match_personas(state.profile, top_n=5)
        state.candidates = matches
        state.awaiting_selection = True
        state.pending_message = message
        self._persist(session, state)
        self._record("persona_cards_shown", session.session_id, count=len(matches))
        return self._canned(
            session, message, format_persona_cards(matches), "awaiting_persona_selection"
        )

    @staticmethod
    def _persona_payload(persona_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not persona_id:
            return None
        try:
            persona = get_persona(persona_id)
        except KeyError:
            return None
        return {
            "persona_id": persona.persona_id,
            "name": persona.name,
            "tagline": persona.tagline,
            "catchphrase": persona.catchphrase,
            "weights": dict(persona.weights),
        }

    def _apply_persona(
        self, result: ConversationResult, state: PersonaState
    ) -> ConversationResult:
        response = result.response
        persona_id = state.active_persona_id
        if not persona_id:
            return result
        try:
            persona = get_persona(persona_id)
        except KeyError:
            return result
        recs = response.trace.get("recommendations") if isinstance(response.trace, dict) else None
        persona_trace = dict(response.trace.get("persona") or {})
        persona_trace.update({
            "persona_id": persona.persona_id,
            "name": persona.name,
            "tagline": persona.tagline,
            "catchphrase": persona.catchphrase,
        })
        response.trace["persona"] = persona_trace
        if not isinstance(recs, list) or not recs:
            return result
        llm_trace = response.trace.get("llm") if isinstance(response.trace.get("llm"), dict) else {}
        if llm_trace.get("answer_source") in {"llm", "llm_verifier_rewrite"}:
            # LLM 已按角色口吻与 persona.ranked 顺序生成回答，保留其文本与推荐顺序
            self._record("persona_recommendation_completed", result.session_id, persona_id)
            return result
        details = {}
        items = []
        for rec in recs:
            if not isinstance(rec, dict) or not rec.get("sku_id"):
                continue
            sku = str(rec["sku_id"])
            items.append(rec)
            details[sku] = {
                "brand": rec.get("brand"),
                "color": rec.get("color"),
                "condition": rec.get("condition"),
                "aspects": rec.get("aspects") or {},
            }
        if not items:
            return result
        session = self.manager.get_session(result.session_id)
        ranked_recs: List[Dict[str, Any]] = []
        by_sku = {str(rec["sku_id"]): rec for rec in items}
        ranked_order = persona_trace.get("ranked")
        if isinstance(ranked_order, list) and ranked_order:
            # 复用 Agent 阶段（含 LLM 三维打分）已算好的角色排序，避免二次排序不一致
            for entry in ranked_order:
                if not isinstance(entry, dict):
                    continue
                original = by_sku.get(str(entry.get("sku_id")))
                if original is None:
                    continue
                merged = dict(original)
                merged["rank"] = len(ranked_recs) + 1
                ranked_recs.append(merged)
        if not ranked_recs:
            try:
                ranking = recommend_for_persona(
                    persona,
                    items,
                    details=details,
                    budget_max_cents=session.budget_max_cents,
                    top_n=3,
                )
            except Exception:  # noqa: BLE001 - 角色重排失败时保留原推荐，不阻断对话
                return result
            ranked_entries = ranking.get("recommendations") or []
            for entry in ranked_entries:
                original = by_sku.get(str(entry.get("sku_id")))
                if original is None:
                    continue
                merged = dict(original)
                merged["rank"] = len(ranked_recs) + 1
                merged["persona_score"] = entry.get("score")
                merged["dimension_scores"] = entry.get("dimension_scores")
                ranked_recs.append(merged)
            if ranked_recs:
                response.trace["persona"]["ranking"] = {
                    "pool_count": ranking["pool"]["count"],
                    "persona_scores": ranking.get("scores"),
                }
        if not ranked_recs:
            return result
        response.trace["recommendations"] = ranked_recs
        session.last_recommendations = ranked_recs
        self.manager._save_session(session)
        self._record("persona_recommendation_completed", result.session_id, persona_id)

        lines = ["「%s」按自己的偏好给你挑了这几款：" % persona.name]
        for index, rec in enumerate(ranked_recs, 1):
            lines.append("%d. %s — %s" % (index, rec.get("title"), _price_text(rec)))
        lines.append("（%s｜口头禅：%s）" % (persona.tagline, persona.catchphrase))
        response.answer = "\n".join(lines)
        return result

    def _canned(
        self,
        session: ConversationSession,
        user_message: str,
        answer: str,
        stage: str,
    ) -> ConversationResult:
        response = AgentResponse(
            run_id=uuid.uuid4().hex,
            intent=Intent.OPEN_ENDED,
            answer=answer,
            verified=True,
            issues=[],
            trace={
                "route": "persona",
                "workflow_stage": stage,
                "tools": [],
                "plan": [],
                "evidence": EvidenceStore().summary(),
                "llm": {},
                "recommendations": [],
            },
        )
        turn_id = session.turns[-1].turn_id + 1 if session.turns else 1
        now = datetime.now().isoformat(timespec="seconds")
        session.turns.append(
            ConversationTurn(
                turn_id=turn_id,
                user=user_message,
                assistant=answer,
                intent=response.intent.value,
                created_at=now,
            )
        )
        if len(session.turns) > self.manager.max_turns:
            session.turns = session.turns[-self.manager.max_turns :]
        session.updated_at = now
        self.manager._save_session(session)
        return ConversationResult(session.session_id, turn_id, response)
