import asyncio
import json
import unittest

from evipick_agent.llm.persona_scorer import LLMPersonaScorer
from evipick_agent.persona.ranking import recommend_for_persona


class FakeProvider:
    provider_name = "test"
    model = "test-model"

    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.messages = None
        self.schema = None

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.messages = messages
        self.schema = schema
        if self.error:
            raise self.error
        return self.response


def _item(sku_id, title, price):
    return {
        "sku_id": sku_id,
        "title": title,
        "current_price_cents": price,
        "currency": "USD",
        "condition": "New",
    }


class LLMPersonaScorerTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            _item("a", "iPhone 15 256GB", 79999),
            _item("b", "iPhone 14 128GB", 52999),
        ]
        self.details = {
            "a": {"brand": "Apple", "color": "Black", "aspects": {"Model": "iPhone 15", "Storage Capacity": "256GB"}},
            "b": {"brand": "Apple", "color": "Midnight", "aspects": {"Model": "iPhone 14", "Storage Capacity": "128GB"}},
        }

    def test_maps_scores_by_sku_and_clamps_out_of_range(self):
        provider = FakeProvider(response={"scores": [
            {"sku_id": "a", "experience_reputation": 12, "imaging": 9.5, "design": -1},
            {"sku_id": "b", "experience_reputation": 7, "imaging": 6, "design": 8},
            {"sku_id": "unknown", "experience_reputation": 10, "imaging": 10, "design": 10},
        ]})
        scorer = LLMPersonaScorer(provider)
        result = asyncio.run(scorer.score(self.items, details=self.details))
        self.assertEqual(set(result), {"a", "b"})
        self.assertEqual(result["a"]["experience_reputation"], 10.0)
        self.assertEqual(result["a"]["imaging"], 9.5)
        self.assertEqual(result["a"]["design"], 0.0)
        self.assertEqual(result["b"]["design"], 8.0)

    def test_provider_failure_falls_back_to_empty(self):
        provider = FakeProvider(error=RuntimeError("boom"))
        scorer = LLMPersonaScorer(provider)
        result = asyncio.run(scorer.score(self.items, details=self.details))
        self.assertEqual(result, {})

    def test_invalid_response_shape_falls_back_to_empty(self):
        provider = FakeProvider(response={"unexpected": True})
        scorer = LLMPersonaScorer(provider)
        result = asyncio.run(scorer.score(self.items, details=self.details))
        self.assertEqual(result, {})

    def test_alternative_container_key_is_accepted(self):
        provider = FakeProvider(response={"items": [
            {"sku_id": "a", "experience_reputation": 7, "imaging": 8, "design": 6},
        ]})
        scorer = LLMPersonaScorer(provider)
        result = asyncio.run(scorer.score(self.items, details=self.details))
        self.assertEqual(result["a"]["experience_reputation"], 7.0)
        self.assertEqual(result["a"]["imaging"], 8.0)
        self.assertEqual(result["a"]["design"], 6.0)

    def test_payload_only_sends_whitelisted_bounded_fields(self):
        items = [{
            "sku_id": "a",
            "title": "X" * 400,
            "current_price_cents": 79999,
            "currency": "USD",
            "internal_secret": "do-not-send",
            "description": "D" * 800,
        }]
        provider = FakeProvider(response={"scores": []})
        scorer = LLMPersonaScorer(provider)
        asyncio.run(scorer.score(items, details={}))
        payload = provider.messages[1].content
        data = json.loads(payload)
        sent = data["items"][0]
        self.assertNotIn("internal_secret", sent)
        self.assertEqual(len(sent["title"]), 120)
        self.assertEqual(len(sent["description"]), 500)
        self.assertEqual(sent["price"], "USD 799.99")

    def test_detail_description_sent_to_model(self):
        details = {
            "a": {
                "brand": "Apple",
                "aspects": {"Model": "iPhone 15"},
                "description": "Factory sealed, 48MP camera",
            }
        }
        provider = FakeProvider(response={"scores": []})
        scorer = LLMPersonaScorer(provider)
        asyncio.run(scorer.score([self.items[0]], details=details))
        sent = json.loads(provider.messages[1].content)["items"][0]
        self.assertEqual(sent["description"], "Factory sealed, 48MP camera")

    def test_images_attached_only_when_enabled(self):
        details = {
            "a": {"img_url": "https://img.test/a.jpg"},
            "b": {"img_url": "https://img.test/b.jpg"},
        }
        provider = FakeProvider(response={"scores": []})
        scorer = LLMPersonaScorer(provider, include_images=True)
        asyncio.run(scorer.score(self.items, details=details))
        self.assertEqual(provider.messages[1].images, (
            "https://img.test/a.jpg",
            "https://img.test/b.jpg",
        ))
        sent = json.loads(provider.messages[1].content)["items"]
        self.assertEqual([entry.get("image_index") for entry in sent], [0, 1])

        provider_off = FakeProvider(response={"scores": []})
        scorer_off = LLMPersonaScorer(provider_off)
        asyncio.run(scorer_off.score(self.items, details=details))
        self.assertEqual(provider_off.messages[1].images, ())
        sent_off = json.loads(provider_off.messages[1].content)["items"]
        self.assertNotIn("image_index", sent_off[0])

    def test_scorer_scores_feed_recommendation_for_persona(self):
        provider = FakeProvider(response={"scores": [
            {"sku_id": "a", "experience_reputation": 8, "imaging": 10, "design": 8},
            {"sku_id": "b", "experience_reputation": 7, "imaging": 5, "design": 7},
        ]})
        scorer = LLMPersonaScorer(provider)
        llm_scores = asyncio.run(scorer.score(self.items, details=self.details))
        result = recommend_for_persona(
            "dami", self.items, details=self.details, llm_scores=llm_scores
        )
        self.assertEqual(result["recommendations"][0]["sku_id"], "a")
        self.assertEqual(result["scores"]["a"]["imaging"], 10.0)


if __name__ == "__main__":
    unittest.main()
