import unittest

from evipick_agent.core.agent import _presented_recommendations
from evipick_agent.core.evidence import EvidenceStore


class RecommendationPayloadTests(unittest.TestCase):
    def setUp(self):
        self.evidence = EvidenceStore()
        self.item = {
            "sku_id": "offer-1", "title": "Test headphones",
            "current_price_cents": 7999, "currency": "USD", "condition": "New",
            "material_url": "https://www.ebay.com/itm/123",
            "img_url": "https://i.ebayimg.com/test.jpg", "shop_name": "test-seller",
            "shipping_cost_cents": 500, "shipping_currency": "USD",
            "observed_at": "2026-10-08T12:00:00Z",
        }
        self.evidence.add("custom_search_step", "commerce_search", {
            "items": [self.item], "source": "ebay_browse_api",
            "price_scope": "listing_price_excludes_shipping_and_checkout_adjustments",
        })

    def project(self):
        return _presented_recommendations(self.item["material_url"], self.evidence)[0]

    def test_search_prices_and_source_metadata_reach_frontend_contract(self):
        result = self.project()
        self.assertEqual(result["current_price_cents"], 7999)
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(result["shipping_cost_cents"], 500)
        self.assertEqual(result["shipping_currency"], "USD")
        self.assertEqual(result["condition"], "New")
        self.assertEqual(result["img_url"], self.item["img_url"])
        self.assertEqual(result["shop_name"], "test-seller")
        self.assertEqual(result["observed_at"], self.item["observed_at"])
        self.assertEqual(result["source"], "ebay_browse_api")

    def test_details_use_exact_offer_id_and_latest_quote_currency(self):
        self.evidence.add("arbitrary_details_step", "commerce_offer_details", {"prices": {
            "another-offer": {"current_price_cents": 100, "currency": "CNY"},
            "offer-1": {"current_price_cents": 6999, "currency": "EUR", "original_price_cents": 8999},
        }})
        result = self.project()
        self.assertEqual(result["current_price_cents"], 6999)
        self.assertEqual(result["currency"], "EUR")
        self.assertEqual(result["original_price_cents"], 8999)
        self.assertIsNone(result["shipping_cost_cents"])

    def test_a_different_offer_cannot_supply_the_price(self):
        self.evidence.add("details", "commerce_offer_details", {"prices": {
            "other": {"current_price_cents": 100, "currency": "CNY"},
        }})
        self.assertEqual(self.project()["current_price_cents"], 7999)
        self.assertEqual(self.project()["currency"], "USD")

    def test_missing_quote_is_not_extracted_from_answer_or_defaulted(self):
        self.evidence = EvidenceStore()
        self.evidence.add("search", "commerce_search", {"items": [{"title": "No quote", "sku_id": "missing"}]})
        result = _presented_recommendations("No quote，USD 19.99", self.evidence)[0]
        self.assertIsNone(result["current_price_cents"])
        self.assertIsNone(result["currency"])

    def test_zero_quote_and_free_shipping_are_not_discarded(self):
        self.evidence.add("details", "commerce_offer_details", {"prices": {
            "offer-1": {"current_price_cents": 0, "currency": "USD", "shipping_cost_cents": 0},
        }})
        self.assertEqual(self.project()["current_price_cents"], 0)
        self.assertEqual(self.project()["shipping_cost_cents"], 0)

    def test_invalid_details_do_not_replace_valid_search_quote(self):
        self.evidence.add("details", "commerce_offer_details", {"prices": {
            "offer-1": {"current_price_cents": -1, "currency": "EUR"},
        }})
        self.assertEqual(self.project()["current_price_cents"], 7999)
        self.assertEqual(self.project()["currency"], "USD")

    def test_projection_does_not_expose_arbitrary_tool_fields(self):
        self.item["internal_secret"] = "do-not-expose"
        self.assertNotIn("internal_secret", self.project())

    def test_cited_order_remains_stable(self):
        second = {**self.item, "sku_id": "offer-2", "title": "Other", "material_url": "https://www.ebay.com/itm/456", "current_price_cents": 9999}
        self.evidence.add("other_search", "commerce_search", {"items": [second]})
        result = _presented_recommendations(second["material_url"] + " " + self.item["material_url"], self.evidence)
        self.assertEqual([item["sku_id"] for item in result], ["offer-2", "offer-1"])
        self.assertEqual([item["current_price_cents"] for item in result], [9999, 7999])

    def test_no_cited_candidate_means_no_arbitrary_search_cards(self):
        self.assertEqual(_presented_recommendations("暂时没有合适的候选，请补充型号。", self.evidence), [])

    def test_title_citations_preserve_answer_order_without_urls(self):
        second = {**self.item, "sku_id": "offer-2", "title": "Second headphones", "material_url": None}
        self.evidence.add("other_search", "commerce_search", {"items": [second]})
        result = _presented_recommendations("Second headphones，然后 Test headphones", self.evidence)
        self.assertEqual([item["sku_id"] for item in result], ["offer-2", "offer-1"])
