import json
import unittest
from datetime import datetime

from evipick_agent.agent import EviPickAgent
from evipick_agent.tools.jd_union import (
    JDUnionClient,
    JDUnionConfig,
    JDUnionError,
    JDUnionTools,
    build_jd_union_registry,
)
from evipick_agent.tools import jd_union as jd_union_module


FIXED_TIME = datetime(2026, 9, 14, 12, 34, 56)


def fixture_transport(url, headers, form, timeout):
    method = form["method"]
    params = json.loads(form["360buy_param_json"])
    if method == "jd.union.open.mcp.promotion.get":
        nested = {
            "code": 200,
            "data": {"clickURL": "https://u.jd.com/example", "jCommand": "测试口令"},
            "requestId": "promo-request",
        }
        return {
            "jd_union_open_mcp_promotion_get_responce": {
                "code": "0",
                "getResult": json.dumps(nested, ensure_ascii=False),
            }
        }

    request = (
        params.get("goodsReqDTO")
        or params.get("goodsReq")
        or params.get("RankGoodsReq")
        or params.get("req")
        or (params if "skuIds" in params else None)
        or {}
    )
    skus = request.get("skuIds") or [100012345678]
    if isinstance(skus, str):
        skus = [int(value) for value in skus.split(",") if value]
    data = []
    for sku in skus:
        data.append(
            {
                "skuId": sku,
                "skuName": "测试降噪耳机",
                "materialUrl": "item.jd.com/%s.html" % sku,
                "brandName": "测试品牌",
                "priceInfo": {
                    "price": 699.0,
                    "lowestPrice": 649.0,
                    "historyPriceDay": 30,
                },
                "couponInfo": {
                    "couponList": [
                        {"discount": 50, "quota": 699, "useEndTime": 1790000000000, "link": "https://coupon.test"}
                    ]
                },
                "imageInfo": {"imageList": [{"url": "//img.test/item.jpg"}]},
                "categoryInfo": {"cid3Name": "蓝牙耳机"},
                "commissionInfo": {"commissionShare": 10},
                "comments": {"goodCommentsShare": 96},
            }
        )
    nested = {"code": 200, "data": data, "requestId": "goods-request", "totalCount": len(data)}
    key = method.replace(".", "_") + "_responce"
    return {key: {"code": "0", "queryResult": json.dumps(nested, ensure_ascii=False)}}


class JDUnionClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = JDUnionConfig(
            app_key="test-app-key",
            secret_key="test-secret-key",
            site_id="test-site-id",
        )
        self.client = JDUnionClient(
            self.config, transport=fixture_transport, clock=lambda: FIXED_TIME
        )

    def test_signing_fixture_and_secret_is_not_transmitted(self):
        form = self.client.build_request("jd.union.open.goods.query", {"goodsReqDTO": {"keyword": "耳机"}})
        self.assertEqual(form["timestamp"], "2026-09-14 12:34:56")
        self.assertEqual(form["sign"], "4592F816DEE34FE9024D8E6F7B189620")
        self.assertNotIn(self.config.secret_key, json.dumps(form))

    def test_access_token_is_sent_only_when_configured(self):
        config = JDUnionConfig("app", "secret", "site", access_token="oauth-token")
        client = JDUnionClient(config, transport=fixture_transport, clock=lambda: FIXED_TIME)
        form = client.build_request("jd.union.open.mcp.promotion.get", {"promotionCodeReq": {}})
        self.assertEqual(form["access_token"], "oauth-token")

    async def test_search_normalizes_prices_coupons_and_urls(self):
        tools = JDUnionTools(self.client, self.config.site_id)
        result = await tools.search("耳机", price_max=100000)
        item = result["items"][0]
        self.assertEqual(item["sku_id"], "100012345678")
        self.assertEqual(item["current_price_cents"], 69900)
        self.assertEqual(item["lowest_price_cents"], 64900)
        self.assertEqual(item["coupons"][0]["discount_cents"], 5000)
        self.assertTrue(item["img_url"].startswith("https://"))

    async def test_new_jingfen_item_id_is_accepted_as_sku(self):
        tools = JDUnionTools(self.client, self.config.site_id)
        raw = {
            "itemId": "100099999999",
            "skuName": "新版字段商品",
            "priceInfo": {"price": 99.9},
            "comments": 12345,
        }
        items = tools._normalize_and_cache([raw])
        self.assertEqual(items[0]["sku_id"], "100099999999")
        self.assertEqual(items[0]["current_price_cents"], 9990)

    async def test_missing_prices_use_authorized_promotion_goods_info(self):
        batch_sizes = []

        def batch_transport(url, headers, form, timeout):
            params = json.loads(form["360buy_param_json"])
            self.assertEqual(
                form["method"], "jd.union.open.goods.promotiongoodsinfo.query"
            )
            batch_sizes.append(len(params["skuIds"].split(",")))
            return fixture_transport(url, headers, form, timeout)

        client = JDUnionClient(self.config, transport=batch_transport, clock=lambda: FIXED_TIME)
        tools = JDUnionTools(client, self.config.site_id)
        result = await tools.price_info([str(100000000000 + index) for index in range(100)])
        self.assertEqual(batch_sizes, [100])
        self.assertEqual(len(result["prices"]), 100)

    async def test_promotion_link_uses_site_id(self):
        tools = JDUnionTools(self.client, self.config.site_id)
        result = await tools.promo_link("100012345678")
        self.assertEqual(result["click_url"], "https://u.jd.com/example")

    async def test_registry_has_required_live_tools(self):
        registry = build_jd_union_registry(
            self.config, transport=fixture_transport, clock=lambda: FIXED_TIME
        )
        self.assertEqual(
            registry.names(),
            [
                "commerce_offer_details",
                "commerce_price_history",
                "commerce_search",
                "jd_price_info",
                "jd_promo_link",
                "jd_search",
                "jd_selected_goods",
                "timing_advisor",
            ],
        )

    async def test_live_registry_runs_through_agent(self):
        registry = build_jd_union_registry(
            self.config, transport=fixture_transport, clock=lambda: FIXED_TIME
        )
        result = await EviPickAgent(registry).run("推荐 1000 元以内的蓝牙耳机")
        self.assertTrue(result.verified, result.issues)
        self.assertIn("¥699.00", result.answer)
        self.assertEqual(result.trace["evidence"]["traceable_price_count"], 3)

    async def test_timing_safely_degrades_without_history(self):
        registry = build_jd_union_registry(
            self.config, transport=fixture_transport, clock=lambda: FIXED_TIME
        )
        result = await EviPickAgent(registry).run("蓝牙耳机现在买还是等双十一")
        self.assertTrue(result.verified, result.issues)
        self.assertIn("缺少完整的 180 天价格序列", result.answer)
        self.assertIn("timing", result.trace["execution_errors"])

    async def test_agent_uses_only_authorized_catalog_apis(self):
        called_methods = []

        def permission_transport(url, headers, form, timeout):
            called_methods.append(form["method"])
            if form["method"] in {
                "jd.union.open.goods.query",
                "jd.union.open.selling.goods.query",
            }:
                self.fail("unavailable goods API must not be called")
            return fixture_transport(url, headers, form, timeout)

        registry = build_jd_union_registry(
            self.config, transport=permission_transport, clock=lambda: FIXED_TIME
        )
        result = await EviPickAgent(registry).run("推荐 1000 元以内的蓝牙耳机")
        self.assertTrue(result.verified, result.issues)
        self.assertIn("¥699.00", result.answer)
        self.assertEqual(result.trace["execution_errors"], {})
        self.assertIn("热销榜和京粉精选池", result.answer)
        self.assertIn("jd.union.open.goods.rank.query", called_methods)
        self.assertIn("jd.union.open.goods.jingfen.query", called_methods)
        self.assertNotIn("jd.union.open.selling.goods.query", called_methods)
        self.assertNotIn("Mock", result.answer)

    async def test_rank_response_fields_are_normalized(self):
        tools = JDUnionTools(self.client, self.config.site_id)
        raw = {
            "skuId": 100088888888,
            "skuName": "高性能游戏笔记本电脑",
            "imageUrl": "//img.test/rank.jpg",
            "wlprice": 7999,
            "purchasePriceInfo": {"purchasePrice": 7499},
            "commissionShare": 8.5,
            "comments": 95,
        }
        item = tools._normalize_and_cache([raw])[0]
        self.assertEqual(item["current_price_cents"], 749900)
        self.assertEqual(item["commission_rate"], 0.085)
        self.assertEqual(item["img_url"], "https://img.test/rank.jpg")

    def test_gaming_laptop_filter_rejects_accessories(self):
        raw = [
            {
                "skuId": 1,
                "skuName": "电脑笔记本游戏电竞音响",
                "wlprice": 199,
            },
            {
                "skuId": 2,
                "skuName": "高性能RTX游戏本笔记本电脑",
                "wlprice": 7999,
            },
            {
                "skuId": 3,
                "skuName": "15.6英寸笔记本游戏本电脑包",
                "wlprice": 99,
            },
        ]
        filtered = jd_union_module._filter_raw_goods(raw, "游戏本", None, None)
        self.assertEqual([item["skuId"] for item in filtered], [2])

    def test_current_purchase_price_updates_lowest_price(self):
        tools = JDUnionTools(self.client, self.config.site_id)
        item = tools._normalize_and_cache(
            [{
                "skuId": 3,
                "skuName": "测试商品",
                "wlprice": 249,
                "purchasePriceInfo": {"purchasePrice": 224.1},
                "lowestPrice": 249,
            }]
        )[0]
        self.assertEqual(item["current_price_cents"], 22410)
        self.assertEqual(item["lowest_price_cents"], 22410)

    async def test_critical_tool_failure_is_not_marked_verified(self):
        def denied_transport(url, headers, form, timeout):
            method = form["method"]
            key = method.replace(".", "_") + "_responce"
            return {
                key: {
                    "code": "0",
                    "queryResult": json.dumps({"code": 403, "message": "无访问权限"}),
                }
            }

        registry = build_jd_union_registry(
            self.config, transport=denied_transport, clock=lambda: FIXED_TIME
        )
        result = await EviPickAgent(registry).run("推荐 1000 元以内的蓝牙耳机")
        self.assertFalse(result.verified)
        self.assertIn("EXECUTION_FAILED", [issue.code for issue in result.issues])


class JDUnionErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_business_error_is_sanitized(self):
        def transport(url, headers, form, timeout):
            return {
                "jd_union_open_goods_query_responce": {
                    "code": "0",
                    "queryResult": json.dumps({"code": 403, "message": "接口无权限"}),
                }
            }

        config = JDUnionConfig("app", "secret", "site")
        client = JDUnionClient(config, transport=transport, clock=lambda: FIXED_TIME)
        with self.assertRaisesRegex(JDUnionError, "接口无权限"):
            await client.execute("jd.union.open.goods.query", {"goodsReqDTO": {}})


if __name__ == "__main__":
    unittest.main()
