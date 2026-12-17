import unittest

from evipick_agent.tools.zol import (
    ZolTools,
    parse_bing_rss,
    parse_zol_review_url,
    parse_zol_reviews,
    parse_zol_search,
    pick_zol_product,
)


class ZolParseTests(unittest.TestCase):
    def test_parse_search_and_pick_product(self):
        html = (
            '<a href="//detail.zol.com.cn/series/57/10918583_1.html">苹果iPhone 17_系列商品</a>'
            '<a href="//detail.zol.com.cn/cell_phone/index2139583.shtml">苹果 iPhone 17（256GB）</a>'
            '<a href="//detail.zol.com.cn/cell_phone/index2139584.shtml">苹果 iPhone 17 Pro（256GB）</a>'
        )
        products = parse_zol_search(html)
        self.assertEqual(len(products), 2)
        self.assertEqual(products[0]["product_id"], "2139583")
        picked = pick_zol_product("iPhone 17 Pro 推荐", products)
        self.assertEqual(picked["product_id"], "2139584")
        self.assertEqual(pick_zol_product("小米 15", products), None)

    def test_parse_review_url(self):
        html = '<a href="/2140/2139583/review.shtml">282人评分</a>'
        self.assertEqual(
            parse_zol_review_url(html),
            "https://detail.zol.com.cn/2140/2139583/review.shtml",
        )
        self.assertEqual(parse_zol_review_url("<html></html>"), "")

    def test_parse_reviews(self):
        html = (
            '<div class="comments-item">'
            '<a class="name" href="#">小汤哥</a>'
            '<div class="words-article"><p>系统流畅，屏幕很惊艳，待机也不错</p></div>'
            '<span class="date">发表于：2025年10月02日 03:23</span>'
            '<a data-rid="22011563">赞</a>'
            '</div>'
            '<div class="comments-item">'
            '<a class="name" href="#">短评</a>'
            '<div class="words-article"><p>好</p></div>'
            '<span class="date">发表于：2025年10月03日</span>'
            '</div>'
        )
        reviews = parse_zol_reviews(html, max_items=5)
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["user"], "小汤哥")
        self.assertEqual(reviews[0]["rid"], "22011563")
        self.assertIn("屏幕很惊艳", reviews[0]["content"])
        self.assertIn("2025年10月02日", reviews[0]["date"])

    def test_parse_bing_rss(self):
        xml = (
            '<?xml version="1.0" encoding="utf-8"?><rss><channel>'
            '<item><title>iPhone 17 评测</title><link>https://example.com/a</link>'
            '<description>续航表现优于上代，散热进步明显</description></item>'
            '<item><title>第二篇</title><link>https://example.com/b</link>'
            '<description>影像升级，但相机仍是短板</description></item>'
            '</channel></rss>'
        )
        news = parse_bing_rss(xml, max_items=5)
        self.assertEqual(len(news), 2)
        self.assertEqual(news[0]["title"], "iPhone 17 评测")
        self.assertIn("续航表现优于上代", news[0]["snippet"])
        self.assertEqual(parse_bing_rss("not xml", max_items=5), [])


class ZolToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_review_source(self):
        tools = ZolTools()
        tools._get = lambda url: (
            '<a href="//detail.zol.com.cn/cell_phone/index2139583.shtml">苹果 iPhone 17（256GB）</a>'
            if "search.zol.com.cn" in url
            else (
                '<a href="/2140/2139583/review.shtml">点评</a>'
                if "index2139583" in url
                else '<div class="comments-item">'
                '<a class="name">用户甲</a>'
                '<div class="words-article"><p>屏幕很惊艳，续航比上一代强不少</p></div>'
                '<span class="date">发表于：2025年10月02日</span>'
                '<a data-rid="1">赞</a></div>'
            )
        )
        result = await tools.search_feeds("iPhone 17", max_notes=5)
        self.assertEqual(result["source"], "zol_reviews")
        self.assertEqual(result["total"], 1)
        self.assertIn("屏幕很惊艳", result["items"][0]["text"])
        self.assertIn("review.shtml", result["items"][0]["url"])

    async def test_fallback_to_bing_web(self):
        tools = ZolTools()
        tools._get = lambda url: (
            '<a href="//detail.zol.com.cn/cell_phone/index1.shtml">别的手机</a>'
            if "search.zol.com.cn" in url
            else (
                '<?xml version="1.0" encoding="utf-8"?><rss><channel>'
                '<item><title>iPhone 17 评测</title><link>https://example.com/n</link>'
                '<description>续航表现优于上代</description></item>'
                '</channel></rss>'
            )
        )
        result = await tools.search_feeds("iPhone 17", max_notes=5)
        self.assertEqual(result["source"], "bing_web")
        self.assertEqual(result["total"], 1)
        self.assertIn("续航表现优于上代", result["items"][0]["text"])


if __name__ == "__main__":
    unittest.main()
