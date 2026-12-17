import base64
import asyncio
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

from evipick_agent.agent import EviPickAgent
from evipick_agent.conversation import ConversationManager
from evipick_agent.evidence import EvidenceStore
from evipick_agent.llm.goal_enricher import LLMGoalEnricher
from evipick_agent.models import Answer, Goal, Intent
from evipick_agent.tools.ebay_browse import (
    EBAY_SCOPE,
    EbayBrowseClient,
    EbayBrowseConfig,
    EbayBrowseTools,
    build_ebay_registry,
)
from evipick_agent.verifier import Verifier


class FixtureTransport:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body, timeout))
        if url.endswith("/identity/v1/oauth2/token"):
            return {"access_token": "fixture-token", "expires_in": 7200}, {}
        return {
            "total": 1,
            "itemSummaries": [{
                "itemId": "v1|123456789|0",
                "title": "Test noise cancelling headphones",
                "price": {"value": "79.99", "currency": "USD"},
                "marketingPrice": {"originalPrice": {"value": "99.99", "currency": "USD"}},
                "itemWebUrl": "https://www.ebay.com/itm/123456789",
                "image": {"imageUrl": "https://i.ebayimg.com/example.jpg"},
                "seller": {"username": "fixture-seller", "feedbackPercentage": "99.8"},
                "condition": "New",
                "buyingOptions": ["FIXED_PRICE"],
                "categories": [{"categoryName": "Headphones"}],
                "shippingOptions": [{"shippingCost": {"value": "5.00", "currency": "USD"}}],
            }],
        }, {}


class EbayBrowseConfigTests(unittest.TestCase):
    def test_oauth_refresh_is_shared_across_request_event_loops(self):
        fixture = FixtureTransport()
        started = threading.Event()
        release = threading.Event()

        def transport(*args):
            started.set()
            if not release.wait(timeout=2):
                raise TimeoutError("test transport did not release")
            return fixture(*args)

        client = EbayBrowseClient(EbayBrowseConfig("id", "secret"), transport=transport)

        def token():
            return asyncio.run(asyncio.wait_for(client.access_token(), 1))

        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(token)
            try:
                self.assertTrue(started.wait(timeout=1))
                others = [pool.submit(token) for _ in range(2)]
                # Keep the refresh pending while other event loops contend.
                time.sleep(0.03)
            finally:
                release.set()
            self.assertEqual([first.result()] + [job.result() for job in others], ["fixture-token"] * 3)
        self.assertEqual(len(fixture.calls), 1)

    def test_environment_specific_credentials_win(self):
        config = EbayBrowseConfig.from_env({
            "EBAY_ENVIRONMENT": "sandbox",
            "EBAY_CLIENT_ID": "generic-id",
            "EBAY_CLIENT_SECRET": "generic-secret",
            "EBAY_SANDBOX_CLIENT_ID": "sandbox-id",
            "EBAY_SANDBOX_CLIENT_SECRET": "sandbox-secret",
            "EBAY_MARKETPLACE_ID": "ebay_hk",
            "EVIPICK_PRICE_HISTORY_DB": "",
        })
        self.assertEqual(config.client_id, "sandbox-id")
        self.assertEqual(config.client_secret, "sandbox-secret")
        self.assertEqual(config.base_url, "https://api.sandbox.ebay.com")
        self.assertEqual(config.currency, "HKD")

    def test_rejects_unknown_marketplace(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            EbayBrowseConfig("id", "secret", marketplace_id="EBAY_UNKNOWN")

    def test_verifier_checks_currency_as_well_as_amount(self):
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {
            "currency": "USD",
            "items": [{"current_price_cents": 7999, "currency": "USD"}],
        })
        self.assertTrue(Verifier().check(Answer("价格是 $79.99"), evidence).passed)
        self.assertFalse(Verifier().check(Answer("价格是 €79.99"), evidence).passed)


class EbayBrowseClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.transport = FixtureTransport()
        self.config = EbayBrowseConfig(
            "client-id", "client-secret", marketplace_id="EBAY_US", history_db_path=None
        )

    async def test_oauth_uses_basic_credentials_and_caches_token(self):
        client = EbayBrowseClient(self.config, transport=self.transport)
        self.assertEqual(await client.access_token(), "fixture-token")
        self.assertEqual(await client.access_token(), "fixture-token")
        self.assertEqual(len(self.transport.calls), 1)
        _, _, headers, body, _ = self.transport.calls[0]
        encoded = headers["Authorization"].split(" ", 1)[1]
        self.assertEqual(base64.b64decode(encoded).decode(), "client-id:client-secret")
        form = parse_qs(body.decode())
        self.assertEqual(form["grant_type"], ["client_credentials"])
        self.assertEqual(form["scope"], [EBAY_SCOPE])

    async def test_lookup_offer_maps_localized_aspects(self):
        class DetailTransport(FixtureTransport):
            def __call__(self, method, url, headers, body, timeout):
                self.calls.append((method, url, headers, body, timeout))
                if url.endswith("/identity/v1/oauth2/token"):
                    return {"access_token": "fixture-token", "expires_in": 7200}, {}
                return {
                    "itemId": "v1|123456789|0",
                    "title": "Apple iPhone 15 256GB Black",
                    "price": {"value": "699.99", "currency": "USD"},
                    "brand": "Apple",
                    "color": "Black",
                    "condition": "New",
                    "itemWebUrl": "https://www.ebay.com/itm/123456789",
                    "localizedAspects": [
                        {"type": "STRING", "name": "Brand", "value": "Apple"},
                        {"type": "STRING", "name": "Model", "value": "iPhone 15"},
                        {"type": "STRING", "name": "Storage Capacity", "value": "256GB"},
                        {"type": "STRING", "name": "Color", "value": "Black"},
                    ],
                    "product": {"aspects": [
                        {"type": "STRING", "name": "Brand", "value": "Apple"},
                        {"type": "STRING", "name": "Model", "value": "iPhone 15"},
                    ]},
                }, {}

        tools = EbayBrowseTools(
            EbayBrowseClient(self.config, transport=DetailTransport()), self.config
        )
        item = await tools.lookup_offer("v1|123456789|0")
        self.assertEqual(item["brand"], "Apple")
        self.assertEqual(item["color"], "Black")
        self.assertEqual(item["aspects"], {
            "Brand": "Apple",
            "Model": "iPhone 15",
            "Storage Capacity": "256GB",
            "Color": "Black",
        })

    async def test_lookup_offer_cleans_description_and_captures_images(self):
        class DetailTransport(FixtureTransport):
            def __call__(self, method, url, headers, body, timeout):
                self.calls.append((method, url, headers, body, timeout))
                if url.endswith("/identity/v1/oauth2/token"):
                    return {"access_token": "fixture-token", "expires_in": 7200}, {}
                return {
                    "itemId": "v1|123456789|0",
                    "title": "Apple iPhone 15 256GB Black",
                    "price": {"value": "699.99", "currency": "USD"},
                    "condition": "New",
                    "itemWebUrl": "https://www.ebay.com/itm/123456789",
                    "image": {"imageUrl": "https://img.test/main.jpg"},
                    "additionalImages": [
                        {"imageUrl": "https://img.test/extra1.jpg"},
                        {"imageUrl": "https://img.test/extra1.jpg"},
                        {"imageUrl": "https://img.test/extra2.jpg"},
                    ],
                    "description": (
                        "<style>.x{color:red}</style><p>Brand new &amp; sealed "
                        "<b>iPhone</b></p><script>alert(1)</script>"
                        + " padding" * 200
                    ),
                }, {}

        tools = EbayBrowseTools(
            EbayBrowseClient(self.config, transport=DetailTransport()), self.config
        )
        item = await tools.lookup_offer("v1|123456789|0")
        self.assertEqual(item["img_url"], "https://img.test/main.jpg")
        self.assertEqual(item["additional_images"], [
            "https://img.test/extra1.jpg",
            "https://img.test/extra2.jpg",
        ])
        self.assertNotIn("<", item["description"])
        self.assertNotIn("alert(1)", item["description"])
        self.assertNotIn("color:red", item["description"])
        self.assertTrue(item["description"].startswith("Brand new & sealed iPhone"))
        self.assertLessEqual(len(item["description"]), 500)

    async def test_offer_details_enriches_candidates_with_aspects(self):
        class SearchAndDetailTransport:
            def __init__(self):
                self.calls = []

            def __call__(self, method, url, headers, body, timeout):
                self.calls.append(url)
                if url.endswith("/identity/v1/oauth2/token"):
                    return {"access_token": "fixture-token", "expires_in": 7200}, {}
                if "/item_summary/search" in url:
                    return {
                        "total": 1,
                        "itemSummaries": [{
                            "itemId": "v1|123456789|0",
                            "title": "Test noise cancelling headphones",
                            "price": {"value": "79.99", "currency": "USD"},
                            "itemWebUrl": "https://www.ebay.com/itm/123456789",
                            "seller": {"username": "fixture-seller", "feedbackPercentage": "99.8"},
                            "condition": "New",
                        }],
                    }, {}
                return {
                    "itemId": "v1|123456789|0",
                    "title": "Test noise cancelling headphones",
                    "price": {"value": "79.99", "currency": "USD"},
                    "brand": "Sony",
                    "condition": "New",
                    "itemWebUrl": "https://www.ebay.com/itm/123456789",
                    "localizedAspects": [
                        {"type": "STRING", "name": "Brand", "value": "Sony"},
                        {"type": "STRING", "name": "Type", "value": "Over-Ear"},
                    ],
                }, {}

        transport = SearchAndDetailTransport()
        tools = EbayBrowseTools(
            EbayBrowseClient(self.config, transport=transport), self.config
        )
        search = await tools.search("headphones", page_size=5)
        self.assertEqual(search["items"][0]["aspects"], {})

        result = await tools.offer_details(["v1|123456789|0"])
        self.assertIn("v1|123456789|0", result["prices"])
        self.assertEqual(result["details"]["v1|123456789|0"]["aspects"], {
            "Brand": "Sony",
            "Type": "Over-Ear",
        })
        self.assertEqual(result["details"]["v1|123456789|0"]["brand"], "Sony")
        self.assertIsNone(result["warning"])

        # 第二次调用命中详情缓存，不再重复请求详情接口
        before = len(transport.calls)
        await tools.offer_details(["v1|123456789|0"])
        self.assertEqual(len(transport.calls), before)

    async def test_offer_details_keeps_price_when_detail_lookup_fails(self):
        tools = EbayBrowseTools(
            EbayBrowseClient(self.config, transport=self.transport), self.config
        )
        await tools.search("headphones", page_size=5)
        result = await tools.offer_details(["v1|123456789|0"])
        self.assertIn("v1|123456789|0", result["prices"])
        self.assertEqual(result["details"], {})
        self.assertEqual(result["warning"], "some_item_details_unavailable")

    async def test_search_normalizes_prices_currency_and_filter(self):
        tools = EbayBrowseTools(
            EbayBrowseClient(self.config, transport=self.transport), self.config
        )
        result = await tools.search("headphones", price_max=10000, page_size=5)
        item = result["items"][0]
        self.assertEqual(item["sku_id"], "v1|123456789|0")
        self.assertEqual(item["current_price_cents"], 7999)
        self.assertEqual(item["original_price_cents"], 9999)
        self.assertEqual(item["shipping_cost_cents"], 500)
        self.assertEqual(item["shipping_currency"], "USD")
        self.assertEqual(item["currency"], "USD")
        search_url = self.transport.calls[-1][1]
        query = parse_qs(urlparse(search_url).query)
        self.assertEqual(query["filter"], ["price:[..100.00],priceCurrency:USD"])
        self.assertEqual(self.transport.calls[-1][2]["X-EBAY-C-MARKETPLACE-ID"], "EBAY_US")

    async def test_registry_runs_through_agent(self):
        registry = build_ebay_registry(self.config, transport=self.transport)
        result = await EviPickAgent(registry, data_source="ebay_browse_api").run(
            "在 eBay 推荐 100 美元以内的降噪耳机"
        )
        self.assertTrue(result.verified, result.issues)
        self.assertIn("$79.99", result.answer)
        self.assertIn("eBay", result.answer)
        self.assertEqual(result.trace["execution_errors"], {})
        candidate = result.trace["recommendations"][0]
        self.assertEqual(candidate["current_price_cents"], 7999)
        self.assertEqual(candidate["currency"], "USD")
        self.assertEqual(candidate["shipping_cost_cents"], 500)
        self.assertEqual(candidate["shipping_currency"], "USD")

    async def test_candidate_quote_survives_session_summary(self):
        registry = build_ebay_registry(self.config, transport=self.transport)
        manager = ConversationManager(EviPickAgent(registry, data_source="ebay_browse_api"))
        result = await manager.chat("在 eBay 推荐 100 美元以内的降噪耳机")
        saved = manager.session_summary(result.session_id)["context"]["last_recommendations"][0]
        self.assertEqual(saved["current_price_cents"], 7999)
        self.assertEqual(saved["currency"], "USD")
        self.assertEqual(saved["condition"], "New")

    async def test_unspecified_platform_uses_ebay_default_without_confirmation(self):
        registry = build_ebay_registry(self.config, transport=self.transport)
        manager = ConversationManager(
            EviPickAgent(registry, data_source="ebay_browse_api")
        )

        first = await manager.chat("我想买抽纸")
        self.assertNotEqual(
            first.response.trace["workflow_stage"],
            "awaiting_platform_confirmation",
        )
        self.assertEqual(first.response.trace["goal"]["platform"], "ebay")
        self.assertEqual(
            first.response.trace["llm"]["platform_selection"],
            "runtime_default",
        )
        self.assertIn("当前商品源已启用", first.response.answer)
        self.assertIn("eBay（EBAY_US）", first.response.answer)
        self.assertIn("预算大概是多少", first.response.answer)
        self.assertEqual(first.response.trace["tools"], [])
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(
            manager.session_summary(first.session_id)["context"]["platform"],
            "ebay",
        )

    async def test_declining_platform_confirmation_does_not_access_ebay(self):
        manager = ConversationManager(
            EviPickAgent(
                build_ebay_registry(self.config, transport=self.transport),
                data_source="ebay_browse_api",
            )
        )
        first = await manager.chat("比较知乎和 eBay 的抽纸")
        declined = await manager.chat("不可以，先不查", first.session_id)

        self.assertEqual(declined.response.trace["workflow_stage"], "platform_declined")
        self.assertEqual(declined.response.trace["tools"], [])
        self.assertEqual(self.transport.calls, [])

    async def test_platform_capability_question_keeps_product_and_pending_phase(self):
        manager = ConversationManager(
            EviPickAgent(
                build_ebay_registry(self.config, transport=self.transport),
                data_source="ebay_browse_api",
            )
        )
        first = await manager.chat("你好，我想买抽纸，比较知乎和 eBay")
        options = await manager.chat("你还可以查询哪里的", first.session_id)

        self.assertEqual(
            options.response.trace["workflow_stage"],
            "awaiting_platform_confirmation",
        )
        self.assertIn("只启用了eBay（EBAY_US）", options.response.answer)
        self.assertIn("其他价格平台没有启用", options.response.answer)
        self.assertEqual(options.response.trace["tools"], [])
        self.assertEqual(self.transport.calls, [])
        self.assertTrue(
            manager.get_session(first.session_id).awaiting_platform_confirmation
        )

        selected = await manager.chat("ebay吧", first.session_id)
        self.assertEqual(selected.response.trace["goal"]["category"], "抽纸")
        self.assertEqual(selected.response.trace["goal"]["platform"], "ebay")
        self.assertEqual(
            selected.response.trace["llm"]["clarification"],
            "shopping_budget_required",
        )
        self.assertIn("预算大概是多少", selected.response.answer)
        self.assertEqual(selected.response.trace["tools"], [])
        self.assertEqual(self.transport.calls, [])

    async def test_unavailable_platform_then_typo_confirmation_keeps_product(self):
        manager = ConversationManager(
            EviPickAgent(
                build_ebay_registry(self.config, transport=self.transport),
                data_source="ebay_browse_api",
            )
        )
        unavailable = await manager.chat("你好，我想买充电器，比较知乎和 eBay")

        self.assertEqual(
            unavailable.response.trace["workflow_stage"],
            "awaiting_platform_confirmation",
        )
        session = manager.get_session(unavailable.session_id)
        self.assertTrue(session.awaiting_platform_confirmation)
        self.assertEqual(session.category, "充电器")
        self.assertIsNone(session.platform)

        selected = await manager.chat("那就eBy吧", unavailable.session_id)
        self.assertEqual(selected.response.trace["goal"]["category"], "充电器")
        self.assertEqual(selected.response.trace["goal"]["platform"], "ebay")
        self.assertIn("预算大概是多少", selected.response.answer)
        self.assertEqual(selected.response.trace["tools"], [])
        self.assertEqual(self.transport.calls, [])

    async def test_goal_enricher_cannot_infer_platform_from_runtime_context(self):
        class PlatformGuessingProvider:
            provider_name = "test"
            model = "platform-guessing"

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                return {
                    "intent": "product_recommend",
                    "confidence": 0.99,
                    "category": "tissues",
                    "keyword": "facial tissues",
                    "budget_min_cents": None,
                    "budget_max_cents": None,
                    "features": [],
                    "platform": "ebay",
                    "search_query": "facial tissues",
                    "currency": "USD",
                }

        enrichment = await LLMGoalEnricher(
            PlatformGuessingProvider()
        ).classify_and_enrich(
            Goal(
                raw_text="我想买抽纸",
                intent=Intent.PRODUCT_RECOMMEND,
                category="抽纸",
                keyword="抽纸",
                search_query="抽纸",
            ),
            allow_intent_override=True,
            marketplace_context={
                "data_source": "ebay_browse_api",
                "marketplace_id": "EBAY_US",
            },
        )

        self.assertIsNone(enrichment.goal.platform)

    async def test_platform_policy_prevents_cross_platform_search(self):
        registry = build_ebay_registry(self.config, transport=self.transport)
        result = await EviPickAgent(registry, data_source="ebay_browse_api").run(
            "比较知乎和 eBay 查一下耳机多少钱"
        )
        self.assertTrue(result.verified)
        self.assertEqual(result.trace["route"], "platform_policy")
        self.assertEqual(result.trace["tools"], [])
        self.assertEqual(self.transport.calls, [])

    async def test_llm_normalizes_chinese_request_before_ebay_search(self):
        class BrainProvider:
            provider_name = "test"
            model = "brain"

            def __init__(self):
                self.goal_messages = None

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                properties = schema.get("properties", {})
                if "intent" in properties:
                    self.goal_messages = messages
                    return {
                        "intent": "price_compare",
                        "confidence": 0.99,
                        "category": "smartphone",
                        "keyword": "iPhone 18 Pro Max",
                        "budget_min_cents": None,
                        "budget_max_cents": None,
                        "features": [],
                        "platform": "ebay",
                        "search_query": "iPhone 18 Pro Max",
                        "currency": "USD",
                    }
                if "verification_decision" in properties:
                    return {
                        "verification_decision": "accept",
                        "reason": "answer uses tool evidence",
                        "issues": [],
                        "revised_answer": None,
                    }
                if "answer" in properties:
                    return {"answer": "eBay 当前刊登价为 $79.99。", "timing_conclusion": None}
                if "decision" in properties:
                    return {
                        "decision": "accept",
                        "reason": "search returned evidence",
                        "missing_requirements": [],
                        "replan_instruction": None,
                        "clarification_question": None,
                    }
                raise AssertionError("unexpected schema")

        provider = BrainProvider()
        registry = build_ebay_registry(self.config, transport=self.transport)
        result = await EviPickAgent(
            registry,
            llm_provider=provider,
            data_source="ebay_browse_api",
        ).run("我想查一下iphone18promax多少钱在ebay上")
        self.assertTrue(result.verified, result.issues)
        search_call = next(call for call in self.transport.calls if "/item_summary/search?" in call[1])
        self.assertEqual(parse_qs(urlparse(search_call[1]).query)["q"], ["iPhone 18 Pro Max"])
        self.assertEqual(result.trace["goal"]["platform"], "ebay")
        self.assertEqual(result.trace["goal"]["search_query"], "iPhone 18 Pro Max")
        self.assertIn("适合目标 eBay 市场", provider.goal_messages[0].content)
        goal_payload = json.loads(provider.goal_messages[1].content)
        self.assertEqual(goal_payload["marketplace_context"]["marketplace_id"], "EBAY_US")

    async def test_rejected_llm_answer_falls_back_to_verified_deterministic_answer(self):
        class RejectingProvider:
            provider_name = "test"
            model = "rejecting"

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                properties = schema.get("properties", {})
                if "intent" in properties:
                    return {
                        "intent": "price_compare", "confidence": 0.99,
                        "category": "headphones", "keyword": "headphones",
                        "budget_min_cents": None, "budget_max_cents": None,
                        "features": [], "platform": "ebay",
                        "search_query": "headphones", "currency": "USD",
                    }
                if "answer" in properties:
                    return {"answer": "只要 $1.00。", "timing_conclusion": None}
                if "verification_decision" in properties:
                    return {
                        "verification_decision": "reject",
                        "reason": "price is not in evidence",
                        "issues": ["untraceable price"],
                        "revised_answer": None,
                    }
                raise AssertionError("unexpected schema")

        result = await EviPickAgent(
            build_ebay_registry(self.config, transport=self.transport),
            llm_provider=RejectingProvider(),
            data_source="ebay_browse_api",
        ).run("headphones 在 eBay 上多少钱")
        self.assertTrue(result.verified, result.issues)
        self.assertIn("$79.99", result.answer)
        self.assertEqual(
            result.trace["llm"]["answer_source"],
            "deterministic_verified_fallback",
        )


if __name__ == "__main__":
    unittest.main()
