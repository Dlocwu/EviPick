import asyncio
import unittest
from datetime import date
from unittest.mock import patch

from evipick_agent.agent import EviPickAgent, _apply_conversation_constraints
from evipick_agent.conversation import (
    ConversationManager,
    ConversationTurn,
    SessionNotFoundError,
    _resolve_recommendation_reference,
)
from evipick_agent.models import AgentResponse, Goal, Intent
from evipick_agent.tools import build_mock_registry
from evipick_agent.tools.jd_ant_planet import AntPlanetJDError


def consent_gated_mock_registry():
    registry = build_mock_registry(today=date(2026, 9, 15))
    spec = registry.get("commerce_search")
    original = spec.handler

    async def search(allow_browser_fallback=False, **kwargs):
        if not allow_browser_fallback:
            raise AntPlanetJDError(
                "browser consent required",
                code="JD_BROWSER_CONSENT_REQUIRED",
            )
        return await original(**kwargs)

    spec.handler = search
    return registry


class ConversationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        agent = EviPickAgent(build_mock_registry(today=date(2026, 9, 15)))
        self.manager = ConversationManager(agent, max_turns=3)

    async def test_concurrent_turns_pass_sequential_ids_to_agent(self):
        session = self.manager.create_session()
        turn_ids = []

        async def run(message, conversation_context):
            turn_ids.append(conversation_context["turn_id"])
            await asyncio.sleep(0.02)
            return AgentResponse("test", Intent.OPEN_ENDED, "你好", True, [], {})

        with patch.object(self.manager.agent, "run", side_effect=run):
            results = await asyncio.gather(
                self.manager.chat("你好", session.session_id),
                self.manager.chat("你好", session.session_id),
            )
        self.assertEqual(turn_ids, [1, 2])
        self.assertEqual([result.turn_id for result in results], [1, 2])

    async def test_cancelled_waiter_does_not_orphan_session_lock(self):
        session = self.manager.create_session()
        session.lock.acquire()
        waiter = asyncio.create_task(self.manager.chat("你好", session.session_id))
        await asyncio.sleep(0.02)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        session.lock.release()
        await asyncio.sleep(0.02)
        acquired = session.lock.acquire(blocking=False)
        # Always release to avoid blocking executor shutdown on regression.
        if acquired or session.lock.locked():
            session.lock.release()
        self.assertTrue(acquired, "a cancelled request must not retain the session lock")
        result = await asyncio.wait_for(self.manager.chat("你好", session.session_id), 1)
        self.assertEqual(result.turn_id, 1)

    async def test_followup_reuses_category_and_budget(self):
        first = await self.manager.chat("预算1000，推荐降噪蓝牙耳机")
        second = await self.manager.chat("那现在能买吗？", first.session_id)
        self.assertEqual(second.session_id, first.session_id)
        self.assertEqual(second.turn_id, 2)
        self.assertEqual(second.response.intent, Intent.TIMING_ADVICE)
        self.assertIn("降噪耳机", second.response.answer)
        summary = self.manager.session_summary(first.session_id)
        self.assertEqual(summary["context"]["category"], "降噪蓝牙耳机")
        self.assertEqual(summary["context"]["budget_max_cents"], 100000)

    async def test_computer_subtype_reply_keeps_previous_budget(self):
        first = await self.manager.chat("我想买电脑，预算10000")
        session = self.manager.get_session(first.session_id)
        effective = self.manager._with_context("游戏本", session)
        self.assertIn("游戏本", effective)
        self.assertIn("预算10000元以内", effective)
        second = await self.manager.chat("游戏本", first.session_id)
        self.assertEqual(second.response.trace["goal"]["budget_max_cents"], 1000000)

    async def test_social_message_does_not_inherit_pending_shopping_context(self):
        first = await self.manager.chat("我想买电脑")
        session = self.manager.get_session(first.session_id)
        self.assertTrue(session.awaiting_clarification)
        self.assertEqual(self.manager._with_context("你好", session), "你好")

    async def test_action_only_followup_keeps_computer_and_budget(self):
        first = await self.manager.chat("我想买电脑，预算10000元")
        session = self.manager.get_session(first.session_id)

        effective = self.manager._with_context("那直接帮我推荐吧", session)

        self.assertIn("之前讨论的商品是电脑", effective)
        self.assertIn("预算10000元以内", effective)
        second = await self.manager.chat("那直接帮我推荐吧", first.session_id)
        self.assertEqual(second.response.trace["goal"]["category"], "电脑")
        self.assertEqual(second.response.trace["goal"]["keyword"], "电脑")
        self.assertEqual(
            second.response.trace["goal"]["budget_max_cents"], 1000000
        )

    async def test_direct_jd_followup_keeps_product_and_disables_xhs(self):
        first = await self.manager.chat("我想买电脑，预算10000元")
        session = self.manager.get_session(first.session_id)
        session.xhs_consent = True

        result = await self.manager.chat("直接查询京东", first.session_id)

        self.assertEqual(result.response.trace["goal"]["category"], "电脑")
        self.assertEqual(result.response.trace["goal"]["keyword"], "电脑")
        self.assertEqual(result.response.trace["goal"]["budget_max_cents"], 1000000)
        self.assertFalse(self.manager.get_session(first.session_id).xhs_consent)
        self.assertIn("commerce_search", result.response.trace["tools"])

    async def test_scenario_and_budget_reply_keep_computer_context_and_strip_surrogate(self):
        first = await self.manager.chat("我想买电脑")
        self.assertIn("预算大概是多少", first.response.answer)

        second = await self.manager.chat("\udce5游戏，1w", first.session_id)
        goal = second.response.trace["goal"]
        self.assertEqual(goal["category"], "电脑")
        self.assertEqual(goal["budget_max_cents"], 1000000)
        self.assertIn("游戏", goal["features"])
        self.assertNotIn("�", second.response.answer)
        self.assertNotIn("\udce5", second.response.answer)
        self.assertIn("commerce_search", second.response.trace["tools"])

    async def test_vague_product_request_is_clarified_before_search(self):
        first = await self.manager.chat("我想买茅台")
        self.assertEqual(first.response.intent, Intent.OPEN_ENDED)
        self.assertIn("预算大概是多少", first.response.answer)
        self.assertEqual(first.response.trace["tools"], [])
        session = self.manager.get_session(first.session_id)
        self.assertTrue(session.awaiting_clarification)
        self.assertEqual(session.category, "茅台")

        second = await self.manager.chat("2000元左右，送人", first.session_id)
        self.assertEqual(second.response.intent, Intent.PRODUCT_RECOMMEND)
        self.assertEqual(second.response.trace["goal"]["keyword"], "茅台")
        self.assertEqual(second.response.trace["goal"]["budget_max_cents"], 200000)
        self.assertIn("commerce_search", second.response.trace["tools"])

    def test_precise_keyword_survives_broader_followup_enrichment(self):
        session = self.manager.create_session()
        first = AgentResponse(
            run_id="first",
            intent=Intent.PRODUCT_RECOMMEND,
            answer="请补充场景",
            verified=True,
            issues=[],
            trace={
                "goal": {"category": "白酒", "keyword": "茅台酒", "features": []},
                "llm": {"clarification": "shopping_details_required"},
                "tools": [],
            },
        )
        self.manager._update_context(session, first, "我想买茅台酒")
        session.turns.append(ConversationTurn(1, "我想买茅台酒", first.answer, first.intent.value, "2026-09-19T00:00:00"))
        self.assertEqual(session.keyword, "茅台酒")
        effective = self.manager._with_context("送礼", session)
        self.assertIn("之前讨论的商品是茅台酒", effective)

        broader = AgentResponse(
            run_id="second",
            intent=Intent.PRODUCT_RECOMMEND,
            answer="预算多少",
            verified=True,
            issues=[],
            trace={
                "goal": {"category": "白酒", "keyword": "白酒", "features": ["送礼"]},
                "llm": {"clarification": "shopping_details_required"},
                "tools": [],
            },
        )
        self.manager._update_context(session, broader, effective)
        self.assertEqual(session.keyword, "茅台酒")

        merged = _apply_conversation_constraints(
            Goal(
                raw_text=effective,
                intent=Intent.PRODUCT_RECOMMEND,
                category="白酒",
                keyword="白酒",
                budget_max_cents=200000,
                features=["送礼"],
            ),
            {
                "preserve_product_context": True,
                "shopping_context": {
                    "category": "白酒",
                    "keyword": "茅台酒",
                    "features": [],
                },
            },
        )
        self.assertEqual(merged.keyword, "茅台酒")

    async def test_jd_access_requires_permission_and_tracks_consent(self):
        manager = ConversationManager(
            EviPickAgent(
                consent_gated_mock_registry(),
                data_source="jd_browser_playwright",
            )
        )
        first = await manager.chat("预算1000元，在京东推荐降噪蓝牙耳机")
        self.assertEqual(first.response.trace["workflow_stage"], "awaiting_jd_access_consent")
        self.assertIn("京东大陆站", first.response.answer)
        self.assertIn("是否允许", first.response.answer)
        self.assertEqual(first.response.trace["tools"], [])
        self.assertTrue(manager.get_session(first.session_id).awaiting_jd_access_consent)
        self.assertTrue(manager.should_launch_jd_login(first.session_id, "允许"))

        second = await manager.chat("允许", first.session_id)
        self.assertTrue(manager.get_session(first.session_id).jd_access_consent)
        self.assertIn("commerce_search", second.response.trace["tools"])

    async def test_declining_jd_access_does_not_run_tools(self):
        manager = ConversationManager(
            EviPickAgent(consent_gated_mock_registry(), data_source="jd_browser_playwright")
        )
        first = await manager.chat("预算1000元，在京东推荐降噪蓝牙耳机")
        second = await manager.chat("不允许打开京东", first.session_id)
        self.assertEqual(second.response.trace["workflow_stage"], "jd_access_declined")
        self.assertEqual(second.response.trace["tools"], [])
        self.assertIn("不会打开或访问京东", second.response.answer)

    async def test_unknown_session_is_rejected(self):
        with self.assertRaises(SessionNotFoundError):
            await self.manager.chat("你好", "0" * 32)

    async def test_history_is_bounded_and_turn_ids_keep_increasing(self):
        result = await self.manager.chat("推荐机械键盘")
        session_id = result.session_id
        for message in ["这个贵不贵", "那现在能买吗", "还有别的吗", "第二个呢"]:
            result = await self.manager.chat(message, session_id)
        summary = self.manager.session_summary(session_id)
        self.assertEqual(len(summary["turns"]), 3)
        self.assertEqual(result.turn_id, 5)

    async def test_delete_session(self):
        result = await self.manager.chat("推荐机械键盘")
        self.assertTrue(self.manager.delete_session(result.session_id))
        self.assertFalse(self.manager.delete_session(result.session_id))

    def test_phase_transition_keeps_waiting_flags_consistent(self):
        session = self.manager.create_session()
        session.transition("awaiting_commerce_confirmation")
        self.assertTrue(session.awaiting_clarification)
        self.assertTrue(session.awaiting_commerce_confirmation)
        self.assertFalse(session.awaiting_xhs_consent)
        self.assertFalse(session.awaiting_jd_access_consent)

        session.transition("idle")
        self.assertFalse(session.awaiting_clarification)
        self.assertFalse(session.awaiting_commerce_confirmation)

    def test_resolves_numbered_recommendation_reference(self):
        recommendations = [
            {"title": "联想拯救者 Y9000P", "sku_id": "1"},
            {"title": "华硕天选 6", "sku_id": "2"},
        ]
        resolved = _resolve_recommendation_reference(
            "查一下小红书，第一款用着怎么样", recommendations
        )
        self.assertEqual(resolved["sku_id"], "1")

    def test_session_capacity_evicts_oldest_inactive_session(self):
        manager = ConversationManager(self.manager.agent, max_sessions=2)
        first = manager.create_session()
        manager.create_session()
        manager.create_session()
        with self.assertRaises(SessionNotFoundError):
            manager.get_session(first.session_id)

    def test_expired_session_is_pruned(self):
        manager = ConversationManager(self.manager.agent, session_ttl_seconds=60)
        session = manager.create_session()
        session.updated_at = "2000-01-01T00:00:00"
        with self.assertRaises(SessionNotFoundError):
            manager.get_session(session.session_id)


if __name__ == "__main__":
    unittest.main()
