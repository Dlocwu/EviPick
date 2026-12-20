from __future__ import annotations

import unittest

from evipick_agent.core.commerce import (
    COMMERCE_OFFER_DETAILS,
    COMMERCE_PRICE_HISTORY,
    COMMERCE_SEARCH,
    COMMERCE_SEARCH_MODELS,
)
from evipick_agent.core.models import Goal, Intent
from evipick_agent.core.template_planner import TemplatePlanner
from evipick_agent.core.router import ROUTES
from evipick_agent.tools.ebay_browse import EbayBrowseTools, EbayCommerceAdapter
from evipick_agent.tools.mock_commerce import MockCommerceAdapter, build_mock_registry


class CommerceProtocolTests(unittest.TestCase):
    def test_routes_and_plans_only_use_canonical_commerce_names(self):
        route_tools = {
            tool
            for route in ROUTES.values()
            for tool in route.tools
        }
        self.assertTrue(
            route_tools
            <= {
                COMMERCE_SEARCH,
                COMMERCE_SEARCH_MODELS,
                COMMERCE_OFFER_DETAILS,
                COMMERCE_PRICE_HISTORY,
                "zhihu_search_feeds",
                "zhihu_model_extract",
                "zhihu_product_review",
                "price_monitor_create",
            }
        )
        self.assertIn(COMMERCE_SEARCH, route_tools)
        self.assertIn(COMMERCE_OFFER_DETAILS, route_tools)

        plan = TemplatePlanner().create(
            Goal("推荐耳机", Intent.PRODUCT_RECOMMEND, category="耳机")
        )
        self.assertEqual(
            [step.tool for step in plan.steps],
            [COMMERCE_SEARCH, COMMERCE_OFFER_DETAILS],
        )

    def test_mock_registry_exposes_canonical_contract_only(self):
        registry = build_mock_registry()
        self.assertEqual(
            set(registry.names()),
            {
                COMMERCE_SEARCH,
                COMMERCE_OFFER_DETAILS,
                COMMERCE_PRICE_HISTORY,
                "price_monitor_create",
            },
        )

    def test_public_adapter_names_have_import_compatibility(self):
        self.assertIs(EbayBrowseTools, EbayCommerceAdapter)
        self.assertIs(MockCommerceAdapter, MockCommerceAdapter)

    def test_model_search_name_is_part_of_the_contract(self):
        self.assertEqual(COMMERCE_SEARCH_MODELS, "commerce_search_models")


if __name__ == "__main__":
    unittest.main()
