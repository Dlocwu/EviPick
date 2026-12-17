import unittest

from evipick_agent.tools.xhs_mcp import XHSMCPError
from evipick_agent.tools.zhihu import ZhihuTools, parse_zhihu_search


class ZhihuParseTests(unittest.TestCase):
    def test_parse_search_v3_payload(self):
        payload = {
            "data": [
                {
                    "type": "search_result",
                    "object": {
                        "id": 123,
                        "type": "answer",
                        "title": "<em>iPhone 15</em> 使用体验",
                        "excerpt": "拍照不错 &amp; 续航一般",
                        "url": "https://www.zhihu.com/question/1/answer/123",
                    },
                },
                {"type": "search_result", "object": {"id": 9, "question": {"name": "手机推荐", "id": 2}}},
            ]
        }
        notes = parse_zhihu_search(payload, max_notes=5)
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0]["title"], "iPhone 15 使用体验")
        self.assertIn("拍照不错", notes[0]["text"])
        self.assertEqual(notes[0]["url"], "https://www.zhihu.com/question/1/answer/123")
        self.assertEqual(notes[1]["url"], "https://www.zhihu.com/question/2")


class ZhihuToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_cookie_raises(self):
        tools = ZhihuTools(cookie="")
        with self.assertRaises(XHSMCPError) as ctx:
            await tools.search_feeds("iPhone 15")
        self.assertEqual(ctx.exception.code, "ZHIHU_NOT_LOGGED_IN")

    async def test_search_feeds_uses_parse(self):
        tools = ZhihuTools(cookie="z_c0=test")
        tools._fetch = lambda keyword, limit: {
            "data": [{"object": {"id": 1, "title": "t", "excerpt": "e", "url": "https://www.zhihu.com/question/1"}}]
        }
        result = await tools.search_feeds("iPhone", max_notes=3)
        self.assertEqual(result["source"], "zhihu_search")
        self.assertEqual(result["total"], 1)


if __name__ == "__main__":
    unittest.main()
