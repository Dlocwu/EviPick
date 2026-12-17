from __future__ import annotations

import unittest

from evipick_agent.agent import EviPickAgent
from evipick_agent.commerce import (
    COMMERCE_OFFER_DETAILS,
    COMMERCE_PRICE_HISTORY,
    COMMERCE_SEARCH,
    COMMERCE_SEARCH_MODELS,
)
from evipick_agent.models import Goal, Intent
from evipick_agent.planner import TemplatePlanner
from evipick_agent.registry import ToolRegistry, ToolSpec
from evipick_agent.router import ROUTES
from evipick_agent.tools.ebay_browse import EbayBrowseTools, EbayCommerceAdapter
from evipick_agent.tools.jd_hybrid import JDCommerceAdapter, JDHybridTools
from evipick_agent.tools.mock_jd import MockCommerceAdapter, MockJdTools, build_mock_registry


class CommerceProtocolTests(unittest.TestCase):
    def test_routes_and_plans_only_use_canonical_commerce_names(self):
        route_tools = {
            tool
            for route in ROUTES.values()
            for tool in route.tools
        }
        self.assertNotIn("jd_search", route_tools)
        self.assertNotIn("jd_price_info", route_tools)
        self.assertIn(COMMERCE_SEARCH, route_tools)
        self.assertIn(COMMERCE_OFFER_DETAILS, route_tools)

        plan = TemplatePlanner().create(
            Goal("推荐耳机", Intent.PRODUCT_RECOMMEND, category="耳机")
        )
        self.assertEqual(
            [step.tool for step in plan.steps],
            [COMMERCE_SEARCH, COMMERCE_OFFER_DETAILS],
        )

    def test_mock_registry_exposes_contract_and_legacy_aliases(self):
        registry = build_mock_registry()
        for name in (
            COMMERCE_SEARCH,
            COMMERCE_OFFER_DETAILS,
            COMMERCE_PRICE_HISTORY,
        ):
            self.assertIsNotNone(registry.get(name))
        for legacy in ("jd_search", "jd_price_info", "timing_advisor"):
            self.assertIsNotNone(registry.get(legacy))

    def test_agent_migrates_an_old_custom_registry_at_boundary(self):
        async def search(**kwargs):
            return {"items": [], "source": "legacy"}

        async def details(**kwargs):
            return {"prices": {}, "source": "legacy"}

        registry = ToolRegistry()
        registry.register(ToolSpec("jd_search", "legacy search", search, ["keyword"]))
        registry.register(ToolSpec("jd_price_info", "legacy details", details, ["sku_ids"]))
        EviPickAgent(registry)
        self.assertIsNotNone(registry.get(COMMERCE_SEARCH))
        self.assertIsNotNone(registry.get(COMMERCE_OFFER_DETAILS))

    def test_public_adapter_names_have_import_compatibility(self):
        self.assertIs(EbayBrowseTools, EbayCommerceAdapter)
        self.assertIs(JDHybridTools, JDCommerceAdapter)
        self.assertIs(MockJdTools, MockCommerceAdapter)

    def test_model_search_name_is_part_of_the_contract(self):
        self.assertEqual(COMMERCE_SEARCH_MODELS, "commerce_search_models")


if __name__ == "__main__":
    unittest.main()
