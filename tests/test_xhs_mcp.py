import json
import asyncio
import unittest

from evipick_agent.agent import EviPickAgent
from evipick_agent.conversation import ConversationManager, ConversationTurn
from evipick_agent.models import Goal, Intent
from evipick_agent.planner import TemplatePlanner, validate_plan
from evipick_agent.tools import build_mock_registry, extract_models, register_xhs_tools
from evipick_agent.tools.xhs_mcp import XHSMCPError, XHSMCPTools
from evipick_agent.xhs_login import _extract_qr_image


class FakeXHS:
    async def search_feeds(self, keyword, max_notes=12, _idempotency_key=""):
        return {
            "items": [
                {
                    "note_id": "n1",
                    "title": "游戏本推荐",
                    "text": "今年更喜欢联想拯救者 Y9000P，也对比过华硕天选 5 Pro。",
                    "url": "https://www.xiaohongshu.com/explore/n1",
                    "captured_at": "2026-09-18T00:00:00+00:00",
                },
                {
                    "note_id": "n2",
                    "title": "万元电脑",
                    "text": "联想拯救者 Y9000P 是我试过的一款。",
                    "url": "https://www.xiaohongshu.com/explore/n2",
                    "captured_at": "2026-09-18T00:00:00+00:00",
                },
            ],
            "total": 2,
        }


class LoggedOutXHS:
    async def search_feeds(self, keyword, max_notes=12, _idempotency_key=""):
        raise XHSMCPError(
            "XHS_MCP_NOT_LOGGED_IN: 未登录",
            code="XHS_MCP_NOT_LOGGED_IN",
        )


class StubMCP(XHSMCPTools):
    def __init__(self, responses):
        super().__init__(
            url="http://127.0.0.1:18060/mcp",
            timeout_seconds=1,
            login_cache_seconds=60,
        )
        self.responses = responses
        self.calls = []

    def _post(self, payload):
        name = payload["params"]["name"]
        self.calls.append(name)
        response = self.responses[name]
        return response() if callable(response) else response


def _mcp_text(value):
    return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": value}]}}


class XHSToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_waiter_does_not_block_future_searches(self):
        client = StubMCP({
            "check_login_status": _mcp_text("✅ 已登录"),
            "search_feeds": _mcp_text('{"feeds": [], "count": 0}'),
        })
        lock = client._browser_workflow_lock
        lock.acquire()
        waiter = asyncio.create_task(client.search_feeds("耳机"))
        await asyncio.sleep(0.02)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        lock.release()
        await asyncio.sleep(0.02)
        acquired = lock.acquire(blocking=False)
        if acquired or lock.locked():
            lock.release()
        self.assertTrue(acquired, "cancelled searches must not hold the browser lock")
        result = await asyncio.wait_for(client.search_feeds("耳机"), 1)
        self.assertEqual(result["items"], [])

    async def test_login_qr_image_is_decoded_from_mcp_content(self):
        image, mime_type = _extract_qr_image(
            {
                "content": [
                    {"type": "text", "text": "请扫码"},
                    {
                        "type": "image",
                        "mimeType": "image/png",
                        "data": "iVBORw0KGgo=",
                    },
                ]
            }
        )
        self.assertEqual(image, b"\x89PNG\r\n\x1a\n")
        self.assertEqual(mime_type, "image/png")

    async def test_logged_out_xhs_becomes_recoverable_login_permission(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, LoggedOutXHS())
        manager = ConversationManager(EviPickAgent(registry))

        result = await manager.chat("预算10000元，请去小红书搜索游戏本")

        self.assertTrue(result.response.verified)
        self.assertEqual(result.response.issues, [])
        self.assertEqual(
            result.response.trace["workflow_stage"],
            "awaiting_xhs_login_consent",
        )
        self.assertIn("是否允许我打开小红书登录二维码", result.response.answer)
        session = manager.get_session(result.session_id)
        self.assertTrue(session.awaiting_xhs_login_consent)
        self.assertTrue(manager.should_launch_xhs_login(result.session_id, "允许"))

        declined = await manager.chat("不允许", result.session_id)
        self.assertTrue(declined.response.verified)
        self.assertEqual(
            declined.response.trace["workflow_stage"], "xhs_login_declined"
        )
        self.assertEqual(manager.get_session(result.session_id).phase, "idle")

    async def test_search_reports_not_logged_in_instead_of_empty_posts(self):
        client = StubMCP(
            {
                "check_login_status": _mcp_text(
                    "❌ 未登录\n\n请使用 get_login_qrcode 工具获取二维码进行登录。"
                ),
                "search_feeds": _mcp_text('{"feeds": [], "count": 0}'),
            }
        )

        with self.assertRaisesRegex(XHSMCPError, "XHS_MCP_NOT_LOGGED_IN"):
            await client.search_feeds("游戏本推荐")

        self.assertEqual(client.calls, ["check_login_status"])

    async def test_empty_search_rechecks_expired_login(self):
        statuses = iter(["✅ 已登录", "❌ 未登录"])
        client = StubMCP(
            {
                "check_login_status": lambda: _mcp_text(next(statuses)),
                "search_feeds": _mcp_text('{"feeds": [], "count": 0}'),
            }
        )

        with self.assertRaisesRegex(XHSMCPError, "XHS_MCP_NOT_LOGGED_IN"):
            await client.search_feeds("游戏本推荐")

        self.assertEqual(
            client.calls,
            ["check_login_status", "search_feeds", "check_login_status"],
        )

    async def test_missing_numbered_candidate_asks_for_product_name(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        manager = ConversationManager(EviPickAgent(registry))
        result = await manager.chat("查一下小红书，第一款用着怎么样")
        self.assertEqual(result.response.trace["tools"], [])
        self.assertIn("商品名称或京东链接", result.response.answer)

    async def test_numbered_jd_candidate_can_be_reviewed_on_xhs(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        manager = ConversationManager(EviPickAgent(registry))
        session = manager.create_session()
        session.category = "游戏本"
        session.keyword = "游戏本"
        session.last_recommendations = [
            {
                "rank": 1,
                "sku_id": "jd-1",
                "title": "联想拯救者 Y9000P 游戏本",
                "material_url": "https://item.jd.com/jd-1.html",
            }
        ]
        session.turns.append(
            ConversationTurn(
                1,
                "推荐游戏本",
                "1. 联想拯救者 Y9000P 游戏本",
                Intent.PRODUCT_RECOMMEND.value,
                "2026-09-19T00:00:00",
            )
        )

        result = await manager.chat(
            "请帮我查询下小红书，第一款用着怎么样", session.session_id
        )
        self.assertEqual(
            result.response.trace["tools"],
            ["xhs_search_feeds", "xhs_product_review"],
        )
        self.assertEqual(
            result.response.trace["goal"]["keyword"],
            "联想拯救者 Y9000P 游戏本",
        )
        self.assertEqual(
            result.response.trace["workflow_stage"], "xhs_review_completed"
        )
        self.assertNotIn("继续拿这 3 个型号去京东", result.response.answer)
        self.assertEqual(manager.get_session(session.session_id).phase, "idle")

    async def test_llm_plans_and_ranks_xhs_results_with_citations(self):
        class XHSAgentProvider:
            provider_name = "deepseek"
            model = "test-xhs-agent"

            def __init__(self):
                self.calls = 0

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "游戏本",
                        "keyword": "游戏本",
                        "budget_min_cents": None,
                        "budget_max_cents": 1000000,
                        "features": ["游戏"],
                    }
                if self.calls == 2:
                    return {
                        "action": "execute",
                        "clarification_question": None,
                        "steps": [
                            {
                                "step_id": "xhs_search",
                                "tool": "xhs_search_feeds",
                                "args_json": json.dumps(
                                    {"keyword": "万元游戏本推荐", "max_notes": 12},
                                    ensure_ascii=False,
                                ),
                                "depends_on": [],
                                "sub_question": "公开笔记有哪些候选？",
                                "critical": True,
                            },
                            {
                                "step_id": "xhs_models",
                                "tool": "xhs_model_extract",
                                "args_json": json.dumps(
                                    {
                                        "notes": {
                                            "$ref": {
                                                "step_id": "xhs_search",
                                                "path": "items",
                                            }
                                        },
                                        "top_k": 10,
                                    },
                                    ensure_ascii=False,
                                ),
                                "depends_on": ["xhs_search"],
                                "sub_question": "提取有来源的候选型号。",
                                "critical": True,
                            },
                        ],
                    }
                if self.calls == 3:
                    return {
                        "recommendations": [
                            {
                                "model": "联想拯救者 Y9000P",
                                "fit_reason": "两篇样本均提到，且内容与游戏场景匹配。",
                                "pros": ["游戏场景讨论较集中"],
                                "cons": [],
                                "evidence_note_ids": ["n1", "n2"],
                                "confidence": 0.8,
                            }
                        ],
                        "summary": "优先展示与游戏需求匹配的候选。",
                    }
                return {
                    "decision": "accept",
                    "reason": "候选有真实帖子引用且符合游戏场景。",
                    "missing_requirements": [],
                    "replan_instruction": None,
                    "clarification_question": None,
                }

        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        provider = XHSAgentProvider()
        manager = ConversationManager(EviPickAgent(registry, llm_provider=provider))
        result = await manager.chat("请去小红书搜预算一万的游戏本")
        self.assertEqual(
            result.response.trace["tools"],
            ["xhs_search_feeds", "xhs_model_extract"],
        )
        self.assertEqual(result.response.trace["planner"]["source"], "llm")
        self.assertEqual(result.response.trace["xhs_analysis"][0]["source"], "llm")
        self.assertEqual(result.response.trace["agent_loop"][0]["review"]["decision"], "accept")
        self.assertIn("适配理由", result.response.answer)
        self.assertIn("https://www.xiaohongshu.com/explore/n1", result.response.answer)
        self.assertIn("LLM 根据你的需求", result.response.answer)

    async def test_model_extraction_counts_unique_notes_and_requires_urls(self):
        result = await extract_models(
            [
                {
                    "note_id": "1",
                    "text": "联想拯救者 Y9000P，联想拯救者 Y9000P",
                    "url": "https://www.xiaohongshu.com/explore/1",
                },
                {
                    "note_id": "2",
                    "text": "联想拯救者 Y9000P 和华硕天选 5 Pro",
                    "url": "https://www.xiaohongshu.com/explore/2",
                },
                {"note_id": "3", "text": "机械革命极光 X", "url": ""},
            ]
        )
        self.assertEqual(result["models"][0]["model"], "联想拯救者 Y9000P")
        self.assertEqual(result["models"][0]["mention_count"], 2)
        self.assertEqual(result["models"][0]["total_notes"], 2)
        self.assertTrue(result["models"][0]["evidence_urls"])
        self.assertTrue(result["models"][0]["evidence_posts"])
        self.assertNotIn("机械革命极光 X", [item["model"] for item in result["models"]])

    async def test_xhs_results_are_shown_before_jd_confirmation(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        manager = ConversationManager(EviPickAgent(registry))
        first = await manager.chat("我想买电脑，预算10000")
        self.assertIn("小红书", first.response.answer)
        second = await manager.chat("我不知道选什么", first.session_id)
        self.assertIn("需要我先搜索小红书", second.response.answer)
        third = await manager.chat("可以，去小红书搜一下", first.session_id)
        self.assertTrue(manager.get_session(first.session_id).xhs_consent)
        self.assertEqual(
            third.response.trace["tools"],
            ["xhs_search_feeds", "xhs_model_extract"],
        )
        self.assertNotIn("洛斐", third.response.answer)
        self.assertIn("联想拯救者 Y9000P", third.response.answer)
        self.assertIn("https://www.xiaohongshu.com/explore/n1", third.response.answer)
        self.assertIn("确认后我才会调用商品源", third.response.answer)
        self.assertTrue(manager.get_session(first.session_id).awaiting_commerce_confirmation)
        self.assertEqual(
            manager.get_session(first.session_id).phase,
            "awaiting_commerce_confirmation",
        )

        fourth = await manager.chat("可以，继续去京东查价格", first.session_id)
        self.assertEqual(
            fourth.response.trace["tools"],
            ["commerce_search_models", "commerce_offer_details"],
        )
        self.assertEqual(fourth.response.trace["workflow_stage"], "commerce_completed")
        self.assertFalse(manager.get_session(first.session_id).awaiting_commerce_confirmation)
        self.assertEqual(manager.get_session(first.session_id).phase, "idle")

    async def test_refusal_downgrades_to_direct_jd(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        manager = ConversationManager(EviPickAgent(registry))
        first = await manager.chat("我想买电脑，预算10000")
        second = await manager.chat("不用小红书，直接查京东", first.session_id)
        self.assertFalse(manager.get_session(first.session_id).xhs_consent)
        self.assertEqual(
            second.response.trace["tools"][:2],
            ["commerce_search", "commerce_offer_details"],
        )

    async def test_uncertain_reply_does_not_replace_computer_category(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        manager = ConversationManager(EviPickAgent(registry))
        first = await manager.chat("我想买电脑，预算10000")
        second = await manager.chat("我也不确定", first.session_id)
        self.assertEqual(second.response.trace["goal"]["category"], "电脑")
        self.assertIn("需要我先搜索小红书", second.response.answer)

    async def test_user_can_stop_after_xhs_evidence(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        manager = ConversationManager(EviPickAgent(registry))
        first = await manager.chat("我想买电脑，预算10000")
        await manager.chat("去小红书搜一下", first.session_id)
        stopped = await manager.chat("先不用查京东", first.session_id)
        self.assertEqual(stopped.response.trace["tools"], [])
        self.assertIn("不调用商品源", stopped.response.answer)

    async def test_jd_confirmation_survives_separate_browser_permission_turn(self):
        registry = build_mock_registry()
        search_spec = registry.get("commerce_search")
        original_search = search_spec.handler

        async def consent_gated_search(allow_browser_fallback=False, **kwargs):
            if not allow_browser_fallback:
                from evipick_agent.tools.jd_ant_planet import AntPlanetJDError

                raise AntPlanetJDError(
                    "browser consent required",
                    code="JD_BROWSER_CONSENT_REQUIRED",
                )
            return await original_search(**kwargs)

        search_spec.handler = consent_gated_search
        register_xhs_tools(registry, FakeXHS())
        manager = ConversationManager(
            EviPickAgent(registry, data_source="jd_browser_playwright")
        )
        first = await manager.chat("我想买电脑，预算10000")
        await manager.chat("去小红书搜一下", first.session_id)

        permission = await manager.chat("继续去京东查价格", first.session_id)
        self.assertEqual(
            permission.response.trace["workflow_stage"],
            "awaiting_jd_access_consent",
        )
        session = manager.get_session(first.session_id)
        self.assertTrue(session.commerce_confirmation)

        completed = await manager.chat("允许", first.session_id)
        self.assertEqual(completed.response.trace["workflow_stage"], "commerce_completed")
        self.assertEqual(
            completed.response.trace["tools"],
            ["commerce_search_models", "commerce_offer_details"],
        )
        self.assertIsNone(manager.get_session(first.session_id).commerce_confirmation)


class XHSPlannerTests(unittest.TestCase):
    def test_consent_plan_stops_after_xhs_evidence(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        goal = Goal(
            "游戏本预算10000",
            Intent.PRODUCT_RECOMMEND,
            category="游戏本",
            keyword="游戏本",
            budget_max_cents=1000000,
        )
        plan = TemplatePlanner().create(goal, xhs_consent=True)
        self.assertEqual(validate_plan(plan, registry, goal), [])
        self.assertEqual(plan.steps[0].tool, "xhs_search_feeds")
        self.assertEqual([step.tool for step in plan.steps], ["xhs_search_feeds", "xhs_model_extract"])

    def test_confirmed_jd_plan_reuses_stored_models(self):
        registry = build_mock_registry()
        register_xhs_tools(registry, FakeXHS())
        goal = Goal(
            "继续查京东",
            Intent.PRODUCT_RECOMMEND,
            category="游戏本",
            keyword="游戏本",
            budget_max_cents=1000000,
        )
        models = [{"model": "联想拯救者 Y9000P", "evidence_urls": ["https://www.xiaohongshu.com/explore/n1"]}]
        plan = TemplatePlanner().create(
            goal,
            xhs_consent=True,
            xhs_models=models,
            commerce_confirmation=True,
        )
        self.assertEqual(validate_plan(plan, registry, goal), [])
        self.assertEqual(
            [step.tool for step in plan.steps],
            ["commerce_search_models", "commerce_offer_details"],
        )


if __name__ == "__main__":
    unittest.main()
