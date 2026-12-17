import unittest

from evipick_agent.tools.jd_ant_planet import (
    AntPlanetJDConfig,
    AntPlanetJDError,
    AntPlanetJDTools,
    JDSearchWithBrowserFallback,
)


def api_response(rows=None):
    return {
        "status_code": 200,
        "message": "success",
        "total": len(rows or []),
        "data": rows or [],
    }


def product_row():
    return {
        "skuId": "1001",
        "skuName": "联想拯救者游戏本",
        "wlPrice": "9999.00",
        "wlPrice_after": "9799.00",
        "materiaUrl": "https://item.jd.com/1001.html",
        "picUrl": "https://img.example/1001.jpg",
        "owner": "g",
        "sales": "88",
        "cname": "游戏本",
    }


class FakeBrowser:
    history_store = None

    def __init__(self):
        self.calls = 0
        self.price_calls = 0

    async def search(self, **kwargs):
        self.calls += 1
        return {"items": [{"sku_id": "browser-1"}], "source": "jd_browser_playwright"}

    async def price_info(self, **kwargs):
        self.price_calls += 1
        return {"prices": {}, "source": "jd_browser_playwright"}

    async def timing_advisor(self, **kwargs):
        return {}

    def health(self):
        return {"status": "ready", "browser_connected": False}


class AntPlanetJDTests(unittest.IsolatedAsyncioTestCase):
    def config(self):
        return AntPlanetJDConfig(api_key="test-key", cache_ttl_seconds=60)

    async def test_search_normalizes_and_caches_results(self):
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload)
            return api_response([product_row()])

        tools = AntPlanetJDTools(self.config(), transport=transport)
        first = await tools.search("游戏本")
        second = await tools.search("游戏本")

        self.assertEqual(first["source"], "ant_planet_jd_public")
        self.assertEqual(first["price_source"], "ant_planet_aggregated_jd")
        self.assertEqual(first["items"][0]["current_price_cents"], 999900)
        self.assertTrue(first["items"][0]["is_self_operated"])
        self.assertTrue(second["cache_hit"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["type"], "goodslist")
        self.assertEqual(calls[0]["source_type"], 1)

    async def test_empty_result_requires_browser_consent(self):
        primary = AntPlanetJDTools(
            self.config(), transport=lambda *_: api_response([])
        )
        browser = FakeBrowser()
        tools = JDSearchWithBrowserFallback(primary, browser)

        with self.assertRaises(AntPlanetJDError) as context:
            await tools.search(keyword="不存在的商品")

        self.assertEqual(context.exception.code, "JD_BROWSER_CONSENT_REQUIRED")
        self.assertEqual(browser.calls, 0)

    async def test_authorized_fallback_uses_browser_only_after_primary_failure(self):
        primary = AntPlanetJDTools(
            self.config(), transport=lambda *_: api_response([])
        )
        browser = FakeBrowser()
        tools = JDSearchWithBrowserFallback(primary, browser)

        result = await tools.search(keyword="游戏本", allow_browser_fallback=True)

        self.assertEqual(result["source"], "jd_browser_playwright")
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["fallback_reason"], "ANT_PLANET_EMPTY_RESULT")
        self.assertEqual(browser.calls, 1)

    async def test_primary_success_never_touches_browser(self):
        primary = AntPlanetJDTools(
            self.config(), transport=lambda *_: api_response([product_row()])
        )
        browser = FakeBrowser()
        tools = JDSearchWithBrowserFallback(primary, browser)

        result = await tools.search(keyword="游戏本", allow_browser_fallback=True)
        prices = await tools.price_info(sku_ids=["1001"])

        self.assertEqual(result["source"], "ant_planet_jd_public")
        self.assertFalse(result["fallback_used"])
        self.assertIn("1001", prices["prices"])
        self.assertEqual(browser.calls, 0)
        self.assertEqual(browser.price_calls, 0)

    async def test_price_lookup_cannot_touch_browser_before_search(self):
        primary = AntPlanetJDTools(
            self.config(), transport=lambda *_: api_response([product_row()])
        )
        browser = FakeBrowser()
        tools = JDSearchWithBrowserFallback(primary, browser)

        with self.assertRaises(AntPlanetJDError) as context:
            await tools.price_info(sku_ids=["1001"])

        self.assertEqual(context.exception.code, "ANT_PLANET_SEARCH_REQUIRED")
        self.assertEqual(browser.price_calls, 0)


if __name__ == "__main__":
    unittest.main()
