import unittest

from evipick_agent.tools.jd_hybrid import JDHybridTools
from evipick_agent.tools.jd_union import JDUnionError


class FakeUnion:
    history_store = None

    def __init__(self):
        self.search_calls = 0
        self.price_calls = 0

    async def search(self, **kwargs):
        self.search_calls += 1
        raise JDUnionError("无访问权限", code="403")

    async def price_info(self, **kwargs):
        self.price_calls += 1
        raise JDUnionError("无访问权限", code="403")


class FakeBrowser:
    history_store = None

    async def search(self, **kwargs):
        return {"items": [{"sku_id": "1"}], "source": "browser"}

    async def price_info(self, **kwargs):
        return {"prices": {"1": {"current_price_cents": 100}}}

    def health(self):
        return {"status": "ready", "browser_connected": True}


class JDHybridToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_and_price_always_use_browser_search_page(self):
        union = FakeUnion()
        tools = JDHybridTools(union, FakeBrowser())

        first = await tools.search(keyword="耳机")
        second = await tools.search(keyword="耳机")
        self.assertFalse(first["fallback_used"])
        self.assertEqual(second["source"], "jd_browser_search_page")
        self.assertEqual(first["price_source"], "jd_search_page")
        self.assertEqual(union.search_calls, 0)

        prices = await tools.price_info(sku_ids=["1"])
        await tools.price_info(sku_ids=["1"])
        self.assertEqual(prices["price_source"], "jd_search_page")
        self.assertEqual(union.price_calls, 0)
        self.assertFalse(tools.health()["union_search_enabled"])


if __name__ == "__main__":
    unittest.main()
