import asyncio
import json
import threading
import time
import unittest
from datetime import date
from unittest.mock import patch

from evipick_agent.agent import EviPickAgent, build_runtime_agent
from evipick_agent.reporter import DeterministicReporter
from evipick_agent.tools.jd_browser import (
    JDBrowserConfig,
    JDBrowserError,
    JDBrowserTools,
    build_jd_browser_registry,
)
from evipick_agent.tools.jd_ant_planet import AntPlanetJDConfig, JDSearchWithBrowserFallback


def search_payload():
    return {
        "items": [
            {
                "sku_id": "100242245494",
                "title": "狼蛛 白色无线机械键盘 办公游戏",
                "current_price": "99.00",
                "original_price": "129.00",
                "shop_name": "狼蛛京东自营旗舰店",
                "comments": "50000",
                "average_score": "5",
                "self_support": True,
                "stock_available": True,
                "deliveryable": True,
                "rank_title": "键盘热卖榜第 1 名",
                "benefits": ["满 99 减 10"],
                "image_url": "jfs/test.jpg",
                "category_id": "875",
            },
            {
                "sku_id": "5028795",
                "title": "雷柏有线机械键盘",
                "current_price": "123.75",
                "original_price": "139.00",
                "shop_name": "雷柏京东自营旗舰店",
                "comments": "3000000",
                "average_score": "4.5",
                "self_support": True,
                "image_url": "//img.example/test.jpg",
                "category_id": "875",
            },
        ],
        "total_count": 200,
        "observed_at": "2026-09-15T15:00:00.000Z",
        "delivery_region": "北京",
    }


class FakeRunner:
    def __init__(self, attached=True):
        self.attached = attached
        self.calls = []

    def __call__(self, command, timeout):
        self.calls.append(list(command))
        if command[-1] == "list":
            browsers = [
                {"name": "test-jd", "status": "open", "attached": True}
            ] if self.attached else []
            return {"browsers": browsers}
        if "open" in command:
            self.attached = True
            return {"result": "opened"}
        if "run-code" in command:
            payload = search_payload()
            if "https://item.jd.com/100242245494.html" in command[-1]:
                payload["items"] = payload["items"][:1]
                payload["total_count"] = 1
            return {"result": json.dumps(payload, ensure_ascii=False)}
        raise AssertionError(command)


class RecoveringRunner(FakeRunner):
    def __init__(self):
        super().__init__()
        self.failed_once = False

    def __call__(self, command, timeout):
        self.calls.append(list(command))
        if command[-1] == "list":
            return {"browsers": [{"name": "test-jd", "status": "open"}]}
        if "close" in command or "open" in command:
            return {"result": "ok"}
        if "run-code" in command:
            if not self.failed_once:
                self.failed_once = True
                raise JDBrowserError("browser has been closed", code="BROWSER_SESSION_LOST")
            return {"result": json.dumps(search_payload(), ensure_ascii=False)}
        raise AssertionError(command)


class TimeoutRunner(FakeRunner):
    def __call__(self, command, timeout):
        self.calls.append(list(command))
        if command[-1] == "list":
            return {"browsers": [{"name": "test-jd", "status": "open"}]}
        if "run-code" in command:
            raise JDBrowserError("search response timed out", code="JD_RESPONSE_TIMEOUT")
        raise AssertionError(command)


class LoginRequiredRunner(FakeRunner):
    def __call__(self, command, timeout):
        self.calls.append(list(command))
        if command[-1] == "list":
            return {"browsers": [{"name": "test-jd", "status": "open"}]}
        if "run-code" in command:
            raise JDBrowserError("JD_LOGIN_REQUIRED", code="JD_LOGIN_REQUIRED")
        raise AssertionError(command)


class SlowRunner(FakeRunner):
    def __init__(self):
        super().__init__()
        self.active = 0
        self.max_active = 0
        self.guard = threading.Lock()

    def __call__(self, command, timeout):
        if "run-code" not in command:
            return super().__call__(command, timeout)
        self.calls.append(list(command))
        with self.guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.03)
        with self.guard:
            self.active -= 1
        return {"result": json.dumps(search_payload(), ensure_ascii=False)}


class QualityRunner(FakeRunner):
    def __call__(self, command, timeout):
        if "run-code" not in command:
            return super().__call__(command, timeout)
        self.calls.append(list(command))
        payload = search_payload()
        payload["items"] = [
            {
                "sku_id": "game-1",
                "title": "联想拯救者 游戏本 笔记本电脑",
                "current_price": "7999.00",
                "comments": "10万+",
                "self_support": True,
                "stock_available": True,
                "deliveryable": True,
            },
            {
                "sku_id": "accessory-1",
                "title": "游戏本散热支架",
                "current_price": "99.00",
                "stock_available": True,
                "deliveryable": True,
            },
            {
                "sku_id": "generic-1",
                "title": "高性能笔记本电脑 酷睿i7 办公游戏学生本",
                "current_price": "5999.00",
                "stock_available": True,
                "deliveryable": True,
            },
            {
                "sku_id": "game-2",
                "title": "华硕天选 游戏笔记本电脑",
                "current_price": "6999.00",
                "stock_available": False,
                "deliveryable": True,
            },
        ]
        payload["total_count"] = 3
        return {"result": json.dumps(payload, ensure_ascii=False)}


class LiquorRunner(FakeRunner):
    def __call__(self, command, timeout):
        if "run-code" not in command:
            return super().__call__(command, timeout)
        self.calls.append(list(command))
        payload = search_payload()
        payload["items"] = [
            {
                "sku_id": "moutai-1",
                "title": "贵州茅台 飞天茅台 53度 单瓶",
                "current_price": "1818.00",
                "stock_available": True,
                "deliveryable": True,
            },
            {
                "sku_id": "wuliangye-1",
                "title": "五粮液 普五八代 双瓶装",
                "current_price": "1660.00",
                "stock_available": True,
                "deliveryable": True,
            },
        ]
        return {"result": json.dumps(payload, ensure_ascii=False)}


class JDBrowserToolsTests(unittest.IsolatedAsyncioTestCase):
    def config(self):
        return JDBrowserConfig(
            cli_path="playwright-cli",
            session_name="test-jd",
            profile_dir="/tmp/evipick-test-jd-profile",
            min_interval_seconds=0,
            interval_jitter_seconds=0,
        )

    def test_default_homepage_is_mainland_jd(self):
        config = JDBrowserConfig.from_env({})
        self.assertEqual(config.homepage, "https://www.jd.com/")
        self.assertEqual(config.min_interval_seconds, 8)
        self.assertEqual(config.interval_jitter_seconds, 4)
        self.assertEqual(config.cache_ttl_seconds, 300)

    def test_runtime_default_uses_browser_registry(self):
        agent = build_runtime_agent(jd_source="browser")
        search_tool = agent.registry.get("jd_search")
        owner = search_tool.handler.__self__
        if isinstance(owner, JDSearchWithBrowserFallback):
            owner = owner.browser
        self.assertIsInstance(owner, JDBrowserTools)
        self.assertEqual(agent.data_source, "ant_planet_with_jd_browser_fallback")

    async def test_search_normalizes_live_browser_result(self):
        runner = FakeRunner()
        tools = JDBrowserTools(self.config(), runner=runner)
        result = await tools.search("机械键盘", page_size=10)

        self.assertEqual(result["source"], "jd_browser_playwright")
        self.assertEqual(result["total_count"], 200)
        self.assertEqual(result["items"][0]["sku_id"], "100242245494")
        self.assertEqual(result["items"][0]["current_price_cents"], 9900)
        self.assertEqual(result["items"][0]["comment_score"], 1.0)
        self.assertTrue(result["items"][0]["is_self_operated"])
        self.assertEqual(result["items"][0]["original_price_cents"], 12900)
        self.assertTrue(result["items"][0]["stock_available"])
        self.assertEqual(result["items"][0]["benefits"], ["满 99 减 10"])
        self.assertEqual(
            result["items"][0]["material_url"],
            "https://item.jd.com/100242245494.html",
        )

    async def test_search_filters_budget_in_cents_and_caches_prices(self):
        tools = JDBrowserTools(self.config(), runner=FakeRunner())
        result = await tools.search("机械键盘", price_max=10000)
        self.assertEqual([item["sku_id"] for item in result["items"]], ["100242245494"])

        prices = await tools.price_info(["100242245494"])
        self.assertEqual(prices["prices"]["100242245494"]["current_price_cents"], 9900)
        self.assertEqual(prices["prices"]["100242245494"]["original_price_cents"], 12900)
        self.assertIsNone(prices["prices"]["100242245494"]["lowest_price_cents"])
        self.assertEqual(prices["price_source"], "jd_search_page")
        self.assertEqual(
            prices["prices"]["100242245494"]["price_source"],
            "jd_search_page",
        )

    async def test_identical_search_uses_short_lived_cache(self):
        runner = FakeRunner()
        tools = JDBrowserTools(self.config(), runner=runner)
        first = await tools.search("机械键盘")
        second = await tools.search("机械键盘")
        self.assertFalse(first["cache_hit"])
        self.assertTrue(second["cache_hit"])
        self.assertEqual(sum("run-code" in command for command in runner.calls), 1)

    async def test_search_filters_accessories_and_unavailable_products(self):
        tools = JDBrowserTools(self.config(), runner=QualityRunner())
        result = await tools.search("游戏本")
        self.assertEqual([item["sku_id"] for item in result["items"]], ["game-1"])
        self.assertEqual(result["filtered_count"], 3)
        self.assertEqual(result["candidate_count"], 1)
        self.assertIn("游戏", result["items"][0]["features"])

    async def test_brand_keyword_does_not_return_other_liquor_brands(self):
        tools = JDBrowserTools(self.config(), runner=LiquorRunner())
        result = await tools.search("茅台酒")
        self.assertEqual([item["sku_id"] for item in result["items"]], ["moutai-1"])
        self.assertEqual(result["filtered_count"], 1)

    async def test_browser_commands_are_serialized_across_concurrent_requests(self):
        runner = SlowRunner()
        tools = JDBrowserTools(self.config(), runner=runner)
        await asyncio.gather(tools.search("机械键盘"), tools.search("蓝牙耳机"))
        self.assertEqual(runner.max_active, 1)

    async def test_missing_session_opens_persistent_headless_browser(self):
        runner = FakeRunner(attached=False)
        tools = JDBrowserTools(self.config(), runner=runner)
        await tools.search("机械键盘")
        self.assertTrue(any("open" in command for command in runner.calls))
        opened = next(command for command in runner.calls if "open" in command)
        self.assertIn("--persistent", opened)
        self.assertIn("--profile", opened)
        self.assertNotIn("--headed", opened)

    async def test_lost_browser_session_is_reattached_once(self):
        runner = RecoveringRunner()
        tools = JDBrowserTools(self.config(), runner=runner)
        result = await tools.search("机械键盘")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(sum("run-code" in command for command in runner.calls), 2)
        self.assertTrue(any("close" in command for command in runner.calls))
        self.assertTrue(any("open" in command for command in runner.calls))

    async def test_timeout_returns_actionable_answer_without_executor_retries(self):
        runner = TimeoutRunner()
        registry = build_jd_browser_registry(
            self.config(), runner=runner, ant_planet_config=AntPlanetJDConfig(api_key="")
        )
        result = await EviPickAgent(
            registry,
            data_source="jd_browser_playwright",
        ).run("预算150元，推荐办公用机械键盘", {"jd_access_consent": True})
        self.assertFalse(result.verified)
        self.assertIn("没有在限定时间内返回商品数据", result.answer)
        self.assertEqual(sum("run-code" in command for command in runner.calls), 1)
        self.assertIn("JD_RESPONSE_TIMEOUT", result.trace["execution_errors"]["search"])

    async def test_expired_login_returns_one_time_login_command(self):
        registry = build_jd_browser_registry(
            self.config(),
            runner=LoginRequiredRunner(),
            ant_planet_config=AntPlanetJDConfig(api_key=""),
        )
        result = await EviPickAgent(
            registry,
            data_source="jd_browser_playwright",
        ).run("预算10000元，推荐游戏本", {"jd_access_consent": True})
        self.assertFalse(result.verified)
        self.assertIn("python3 -m evipick_agent.jd_login", result.answer)
        self.assertIn("后台无感", result.answer)

    async def test_hybrid_browser_login_failure_keeps_actionable_command(self):
        registry = build_jd_browser_registry(
            self.config(),
            runner=LoginRequiredRunner(),
            ant_planet_config=AntPlanetJDConfig(api_key=""),
        )
        result = await EviPickAgent(
            registry,
            data_source="jd_union_api_with_browser_fallback",
        ).run("预算10000元，推荐游戏本", {"jd_access_consent": True})
        self.assertIn("python3 -m evipick_agent.jd_login", result.answer)

    async def test_timing_advisor_uses_sufficient_local_history(self):
        tools = JDBrowserTools(self.config(), runner=FakeRunner())
        tools._price_cache["1001"] = {
            "price_percentile": 0.10,
            "history_distinct_days": 30,
            "history_quality": "sufficient",
            "timing_ready": True,
        }
        with patch("evipick_agent.tools.jd_browser.date", wraps=date) as clock:
            clock.today.return_value = date(2026, 9, 15)
            timing = await tools.timing_advisor("1001", "机械键盘")
        self.assertEqual(timing["timing_score"], "buy_now")
        self.assertEqual(timing["history_distinct_days"], 30)

    async def test_timing_advisor_rejects_thin_history(self):
        tools = JDBrowserTools(self.config(), runner=FakeRunner())
        tools._price_cache["1001"] = {
            "price_percentile": 0.10,
            "history_distinct_days": 29,
            "history_quality": "insufficient",
            "timing_ready": False,
        }
        with self.assertRaises(JDBrowserError) as context:
            await tools.timing_advisor("1001", "机械键盘")
        self.assertEqual(context.exception.code, "HISTORY_INSUFFICIENT")

    async def test_registry_runs_through_agent_with_traceable_prices(self):
        registry = build_jd_browser_registry(
            self.config(), runner=FakeRunner(), ant_planet_config=AntPlanetJDConfig(api_key="")
        )
        result = await EviPickAgent(registry).run(
            "推荐 150 元以内的机械键盘", {"jd_access_consent": True}
        )
        self.assertTrue(result.verified, result.issues)
        self.assertIn("¥99.00", result.answer)
        self.assertIn("页面原价 ¥129.00", result.answer)
        self.assertIn("狼蛛京东自营旗舰店", result.answer)
        self.assertIn("https://item.jd.com/100242245494.html", result.answer)
        self.assertIn("京东后台浏览器", result.answer)
        self.assertIn("采集时间：", result.answer)
        self.assertIn("页面配送地区：北京", result.answer)
        self.assertEqual(result.trace["evidence"]["traceable_price_count"], 4)

    async def test_timing_answer_reports_actual_local_history_days(self):
        tools = JDBrowserTools(self.config(), runner=FakeRunner())
        tools._price_cache["100242245494"] = {
            "current_price_cents": 9900,
            "price_percentile": 0.10,
            "history_distinct_days": 30,
            "history_sample_count": 30,
            "history_quality": "sufficient",
            "timing_ready": True,
        }
        timing = await tools.timing_advisor("100242245494", "机械键盘")
        answer = DeterministicReporter()._timing(
            {"sku_id": "100242245494", "title": "狼蛛机械键盘"},
            {"100242245494": tools._price_cache["100242245494"]},
            timing,
        )
        self.assertIn("基于本地 30 个自然日价格样本", answer.text)
        self.assertNotIn("近 180 天", answer.text)

    async def test_timing_answer_explains_local_history_threshold(self):
        registry = build_jd_browser_registry(
            self.config(), runner=FakeRunner(), ant_planet_config=AntPlanetJDConfig(api_key="")
        )
        result = await EviPickAgent(
            registry,
            data_source="jd_browser_playwright",
        ).run("机械键盘现在买还是等", {"jd_access_consent": True})
        self.assertIn("价格历史不足 30 个连续性合格的自然日", result.answer)

    async def test_product_url_searches_and_returns_only_exact_sku(self):
        runner = FakeRunner()
        tools = JDBrowserTools(self.config(), runner=runner)
        result = await tools.search("https://item.jd.com/100242245494.html")
        self.assertEqual([item["sku_id"] for item in result["items"]], ["100242245494"])
        run_code = next(command for command in runner.calls if "run-code" in command)
        self.assertIn("page.goto", run_code[-1])
        self.assertIn("100242245494", run_code[-1])


if __name__ == "__main__":
    unittest.main()
