import tempfile
import unittest
from pathlib import Path

from evipick_agent.core.agent import EviPickAgent, _presented_recommendations
from evipick_agent.core.conversation import ConversationManager
from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.core.executor import PlanExecutor
from evipick_agent.core.models import (
    Goal,
    Intent,
    Plan,
    PlanStep,
    Ref,
)
from evipick_agent.core.registry import ToolRegistry, ToolSpec
from evipick_agent.core.relevance import filter_search_result
from evipick_agent.tools.mock_commerce import MockCommerceAdapter, build_mock_registry


class RelevanceTests(unittest.TestCase):
    def setUp(self):
        self.goal = Goal("选一台轻薄本", Intent.PRODUCT_RECOMMEND, category="轻薄本", keyword="轻薄本")

    def test_laptop_search_removes_phones_headphones_and_accessories(self):
        good = {"sku_id": "laptop", "title": "Dell XPS 13", "category": "Laptops & Netbooks"}
        items = [good, {"title": "Sony WH-1000XM6 Headphones"}, {"title": "Apple iPhone 16"},
                 {"title": "Charger for Dell XPS Laptop"}, {"title": "ThinkPad laptop replacement battery"},
                 {"title": "联想笔记本电脑内胆包"}, {"title": "Headphones for MacBook laptop"},
                 {"title": "纸质 notebook", "category": "Stationery"},
                 {"title": "MacBook Air", "category": "笔记本保护套"}]
        result = filter_search_result({"items": items, "source": "fixture"}, self.goal)
        self.assertEqual(result["items"], [good])
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["relevance_filter"]["removed"], 8)
        self.assertEqual(len(items), 9, "filtering must not mutate the adapter cache")

    def test_english_goal_and_model_only_titles_are_supported(self):
        for title in ("Apple MacBook Air 13", "Lenovo ThinkPad X1 Carbon", "Huawei MateBook 14", "Asus Zenbook 14"):
            with self.subTest(title=title):
                goal = Goal("thin and light laptop", Intent.PRODUCT_RECOMMEND, category="laptop")
                self.assertEqual(len(filter_search_result({"items": [{"title": title}]}, goal)["items"]), 1)

    def test_complete_laptop_with_bundled_charger_is_kept(self):
        item = {"title": "Dell XPS Laptop with charger and headphones"}
        self.assertEqual(filter_search_result({"items": [item]}, self.goal)["items"], [item])

    def test_unknown_product_family_is_not_blocked_by_a_whitelist(self):
        payload = {"items": [{"title": "露营帐篷"}]}
        goal = Goal("买露营帐篷", Intent.PRODUCT_RECOMMEND, category="露营帐篷")
        self.assertEqual(filter_search_result(payload, goal), payload)

    def test_buying_laptop_accessories_does_not_require_a_complete_laptop(self):
        payload = {"items": [{"title": "Charger for Dell Laptop"}]}
        goal = Goal("买笔记本充电器", Intent.PRODUCT_RECOMMEND, category="笔记本充电器")
        self.assertEqual(filter_search_result(payload, goal), payload)

    def test_rejected_result_does_not_supply_ui_candidates_even_if_cited(self):
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {"items": [{"title": "iPhone 16", "sku_id": "phone"}]})
        self.assertEqual(_presented_recommendations("iPhone 16", evidence, self.goal), [])


class RelevanceFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_irrelevant_results_are_removed_before_details_and_evidence(self):
        registry = ToolRegistry()
        requested = []

        async def search(**kwargs):
            return {"items": [
                {"sku_id": "phone", "title": "iPhone 16", "current_price_cents": 659900},
                {"sku_id": "laptop", "title": "Lenovo ThinkPad X1 laptop", "current_price_cents": 599900},
                {"sku_id": "headphones", "title": "Sony Headphones", "current_price_cents": 69900},
            ]}

        async def details(sku_ids, **kwargs):
            requested.extend(sku_ids)
            return {"prices": {sku: {"current_price_cents": 599900} for sku in sku_ids}}

        registry.register(ToolSpec("commerce_search", "search", search))
        registry.register(ToolSpec("commerce_offer_details", "details", details))
        plan = Plan([
            PlanStep("search", "commerce_search", {"keyword": "轻薄本"}, [], "search"),
            PlanStep("prices", "commerce_offer_details", {"sku_ids": Ref("search", "items.*.sku_id")}, ["search"], "details"),
        ])
        evidence = EvidenceStore()
        goal = Goal("选一台轻薄本", Intent.PRODUCT_RECOMMEND, category="轻薄本")
        execution = await PlanExecutor(registry).execute(plan, "run", evidence, goal=goal)
        self.assertEqual(requested, ["laptop"])
        self.assertEqual(execution.errors, {})
        self.assertFalse(evidence.can_trace_price(659900))
        self.assertNotIn("iPhone", str(evidence.llm_view()))
        self.assertEqual(evidence.summary()["relevance_filters"]["search"]["removed"], 2)

    async def test_all_irrelevant_results_produce_no_candidates(self):
        registry = build_mock_registry()
        async def search(**kwargs):
            return {"items": [{"sku_id": "phone", "title": "iPhone 16"}]}
        registry.get("commerce_search").handler = search
        result = await EviPickAgent(registry).run("预算6000元，推荐办公用轻薄本")
        self.assertEqual(result.trace["recommendations"], [])
        self.assertIn("已排除无关商品", result.answer)
        self.assertNotIn("iPhone", result.answer)
        self.assertTrue(result.verified, result.issues)

    async def test_mock_unknown_or_over_budget_search_stays_empty(self):
        adapter = MockCommerceAdapter()
        for query, budget in (("露营帐篷", None), ("轻薄本", 10000), ("Dell XPS laptop", None), ("", None)):
            with self.subTest(query=query):
                result = await adapter.search(query, price_max=budget)
                self.assertEqual(result["items"], [])

    async def test_laptop_multiturn_recommendations_match_answer_and_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ConversationManager(EviPickAgent(build_mock_registry(monitor_db_path=str(Path(directory) / "prices.sqlite3")), data_source="mock_ebay"))
            first = await manager.chat("帮我选一台轻薄本")
            second = await manager.chat("预算6000元，办公，不用知乎，直接推荐", first.session_id)
            candidates = second.response.trace["recommendations"]
            self.assertEqual(len(candidates), 3)
            for item in candidates:
                self.assertIn("笔记本", item["title"])
                self.assertIn(item["title"], second.response.answer)
                self.assertLessEqual(item["current_price_cents"], 600000)
            self.assertEqual(manager.session_summary(first.session_id)["context"]["last_recommendations"], candidates)
            self.assertNotIn("耳机", second.response.answer)
            self.assertNotIn("iPhone", second.response.answer)

    async def test_product_switch_and_empty_search_clear_previous_candidates(self):
        manager = ConversationManager(EviPickAgent(build_mock_registry(), data_source="mock_ebay"))
        first = await manager.chat("预算1000元，推荐蓝牙耳机")
        self.assertTrue(manager.get_session(first.session_id).last_recommendations)
        second = await manager.chat("我想买轻薄本，预算100元，不用知乎，直接查", first.session_id)
        self.assertEqual(second.response.trace["recommendations"], [])
        self.assertEqual(manager.get_session(first.session_id).last_recommendations, [])


if __name__ == "__main__":
    unittest.main()
