import os
import tempfile
import unittest
from pathlib import Path

from evipick_agent.llm.persona_scorer import LLMPersonaScorer
from evipick_agent.core.product_cache import ProductCache, get_default_product_cache
from evipick_agent.tools.ebay_browse import EbayBrowseConfig, EbayCommerceAdapter


class _ScorerProvider:
    provider_name = "fake"
    model = "fake-model"

    def __init__(self):
        self.calls = 0
        self.last_items = []

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.calls += 1
        import json

        payload = json.loads(messages[1].content)
        self.last_items = [item["sku_id"] for item in payload["items"]]
        return {
            "scores": [
                {
                    "sku_id": item["sku_id"],
                    "experience_reputation": 7,
                    "imaging": 8,
                    "design": 6,
                }
                for item in payload["items"]
            ]
        }


class ProductCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "cache.sqlite")
        self._caches = []

    def tearDown(self):
        for cache in self._caches:
            try:
                cache.close()
            except Exception:
                pass
        self.temp.cleanup()

    def _cache(self, **kwargs):
        cache = ProductCache(self.path, **kwargs)
        self._caches.append(cache)
        return cache

    def test_details_roundtrip_and_ttl(self):
        cache = self._cache()
        cache.set_details("sku-1", {"brand": "Apple", "aspects": {"Model": "iPhone 15"}})
        self.assertEqual(cache.get_details("sku-1")["brand"], "Apple")
        self.assertIsNone(cache.get_details("missing"))

        expired = self._cache(details_ttl_seconds=-1)
        self.assertIsNone(expired.get_details("sku-1"))

    def test_scores_are_scoped_by_prompt_version(self):
        cache = self._cache()
        cache.set_scores({"sku-1": {"imaging": 8.0, "design": 6.0}}, "v1")
        self.assertEqual(cache.get_scores(["sku-1", "sku-2"], "v1")["sku-1"]["imaging"], 8.0)
        self.assertEqual(cache.get_scores(["sku-1"], "v2"), {})

    def test_env_empty_disables_default_cache(self):
        original = os.environ.get("EVIPICK_PRODUCT_CACHE_DB")
        os.environ["EVIPICK_PRODUCT_CACHE_DB"] = ""
        try:
            self.assertIsNone(get_default_product_cache())
        finally:
            if original is None:
                os.environ.pop("EVIPICK_PRODUCT_CACHE_DB", None)
            else:
                os.environ["EVIPICK_PRODUCT_CACHE_DB"] = original


class ScorerCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "cache.sqlite")
        self._caches = []

    def tearDown(self):
        for cache in self._caches:
            try:
                cache.close()
            except Exception:
                pass
        self.temp.cleanup()

    async def test_second_call_uses_cache_without_llm(self):
        cache = ProductCache(self.path)
        self._caches.append(cache)
        provider = _ScorerProvider()
        scorer = LLMPersonaScorer(provider, cache=cache)
        items = [{"sku_id": "a", "title": "iPhone 15"}, {"sku_id": "b", "title": "iPhone 14"}]

        first = await scorer.score(items)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(set(first), {"a", "b"})

        second = await scorer.score(items)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(second["a"]["imaging"], 8.0)

    async def test_partial_cache_only_scores_missing_skus(self):
        cache = ProductCache(self.path)
        self._caches.append(cache)
        cache.set_scores({"a": {"experience_reputation": 5.0, "imaging": 5.0, "design": 5.0}}, "v1")
        provider = _ScorerProvider()
        scorer = LLMPersonaScorer(provider, cache=cache)
        items = [{"sku_id": "a", "title": "iPhone 15"}, {"sku_id": "b", "title": "iPhone 14"}]

        result = await scorer.score(items)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(provider.last_items, ["b"])
        self.assertEqual(result["a"]["imaging"], 5.0)
        self.assertEqual(result["b"]["imaging"], 8.0)


class _FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    async def get(self, path, params):
        self.calls += 1
        return self.payload


class EbayDetailCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "cache.sqlite")
        self._adapters = []

    def tearDown(self):
        for adapter in self._adapters:
            cache = getattr(adapter, "_product_cache", None)
            if cache is not None:
                try:
                    cache.close()
                except Exception:
                    pass
        self.temp.cleanup()

    async def test_second_adapter_reuses_cached_details(self):
        raw = {
            "itemId": "v1|110591720055|0",
            "title": "Apple iPhone 15 256GB Black",
            "price": {"value": "699.99", "currency": "USD"},
            "condition": "New",
            "localizedAspects": [
                {"name": "Brand", "value": "Apple"},
                {"name": "Model", "value": "iPhone 15"},
            ],
        }
        config = EbayBrowseConfig(
            "id", "secret", marketplace_id="EBAY_US", history_db_path=None, cache_db_path=self.path
        )
        client1 = _FakeClient(raw)
        adapter1 = EbayCommerceAdapter(client1, config)
        self._adapters.append(adapter1)
        await adapter1.lookup_offer("v1|110591720055|0")
        self.assertEqual(client1.calls, 1)

        client2 = _FakeClient(raw)
        adapter2 = EbayCommerceAdapter(client2, config)
        self._adapters.append(adapter2)
        result = await adapter2.offer_details(["v1|110591720055|0"])
        self.assertEqual(client2.calls, 0)
        self.assertEqual(result["details"]["v1|110591720055|0"]["brand"], "Apple")


if __name__ == "__main__":
    unittest.main()
