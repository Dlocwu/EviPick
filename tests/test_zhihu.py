import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from evipick_agent.core.agent_loop import _user_action_error_codes
from evipick_agent.tools import zhihu as zhihu_module
from evipick_agent.tools.zhihu import (
    ZhihuError,
    ZhihuTools,
    _matches_model,
    extract_models,
    parse_zhihu_search,
)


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

    def test_parse_constructs_answer_url_and_deduplicates(self):
        payload = {
            "data": [
                {
                    "object": {
                        "id": 456,
                        "type": "answer",
                        "excerpt": "降噪表现",
                        "question": {"id": 12, "name": "降噪耳机推荐"},
                    }
                },
                {
                    "object": {
                        "id": 456,
                        "type": "answer",
                        "excerpt": "重复条目",
                        "url": "/question/12/answer/456",
                    }
                },
                {
                    "object": {
                        "id": 789,
                        "type": "article",
                        "title": "耳机横评",
                        "url": "/p/789",
                    }
                },
            ]
        }
        notes = parse_zhihu_search(payload, max_notes=5)
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0]["url"], "https://www.zhihu.com/question/12/answer/456")
        self.assertEqual(notes[0]["title"], "降噪耳机推荐")
        self.assertEqual(notes[1]["url"], "https://www.zhihu.com/p/789")


class ZhihuToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_cookie_raises(self):
        tools = ZhihuTools(cookie="")
        with self.assertRaises(ZhihuError) as ctx:
            await tools.search_feeds("iPhone 15")
        self.assertEqual(ctx.exception.code, "ZHIHU_NOT_LOGGED_IN")

    async def test_search_feeds_uses_parse(self):
        tools = ZhihuTools(cookie="z_c0=test")
        tools._fetch = lambda keyword, limit, offset=0: {
            "data": [{"object": {"id": 1, "title": "t", "excerpt": "e", "url": "https://www.zhihu.com/question/1"}}]
        }
        result = await tools.search_feeds("iPhone", max_notes=3)
        self.assertEqual(result["source"], "zhihu_search")
        self.assertEqual(result["total"], 1)

    async def test_search_feeds_paginates_until_limit(self):
        tools = ZhihuTools(cookie="z_c0=test", retry_delay_seconds=0)
        calls = []

        def fetch(keyword, limit, offset=0):
            calls.append((keyword, limit, offset))
            total = 3
            entries = [
                {
                    "object": {
                        "id": offset + index + 1,
                        "type": "answer",
                        "title": "回答 %d" % (offset + index + 1),
                        "excerpt": "内容",
                        "url": "https://www.zhihu.com/question/1/answer/%d" % (offset + index + 1),
                    }
                }
                for index in range(min(limit, total - offset))
            ]
            return {
                "data": entries,
                "paging": {"is_end": offset + len(entries) >= total, "totals": total},
            }

        tools._fetch = fetch
        with patch.object(zhihu_module, "_ZHIHU_PAGE_SIZE", 2):
            result = await tools.search_feeds("降噪耳机", max_notes=3)
        self.assertEqual(result["total"], 3)
        self.assertEqual([call[2] for call in calls], [0, 2])

    async def test_search_feeds_retries_transient_error(self):
        tools = ZhihuTools(cookie="z_c0=test", retry_attempts=2, retry_delay_seconds=0)
        calls = {"count": 0}

        def fetch(keyword, limit, offset=0):
            calls["count"] += 1
            if calls["count"] == 1:
                raise URLError("temporary failure")
            return {
                "data": [
                    {
                        "object": {
                            "id": 1,
                            "title": "体验",
                            "excerpt": "不错",
                            "url": "https://www.zhihu.com/question/1/answer/1",
                        }
                    }
                ]
            }

        tools._fetch = fetch
        result = await tools.search_feeds("耳机", max_notes=1)
        self.assertEqual(calls["count"], 2)
        self.assertEqual(result["total"], 1)

    async def test_search_feeds_maps_forbidden_to_not_logged_in(self):
        tools = ZhihuTools(cookie="z_c0=expired", retry_attempts=1, retry_delay_seconds=0)

        def fetch(keyword, limit, offset=0):
            raise HTTPError("https://www.zhihu.com", 403, "Forbidden", {}, None)

        tools._fetch = fetch
        with self.assertRaises(ZhihuError) as ctx:
            await tools.search_feeds("耳机", max_notes=1)
        self.assertEqual(ctx.exception.code, "ZHIHU_NOT_LOGGED_IN")

    async def test_search_feeds_wraps_unexpected_payload_error(self):
        tools = ZhihuTools(cookie="z_c0=test", retry_attempts=1, retry_delay_seconds=0)
        tools._fetch = lambda keyword, limit, offset=0: {"error": {"code": 429, "message": "rate limited"}}
        with self.assertRaises(ZhihuError) as ctx:
            await tools.search_feeds("耳机", max_notes=1)
        self.assertEqual(ctx.exception.code, "ZHIHU_SEARCH_ERROR")


class ZhihuModelExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_extracts_models_across_categories(self):
        notes = [
            {
                "note_id": "n1",
                "title": "通勤降噪耳机怎么选",
                "text": "索尼 WH-1000XM5 降噪很强，Bose QC45 佩戴舒适",
                "url": "https://www.zhihu.com/question/1/answer/1",
                "captured_at": "2026-09-19T00:00:00+00:00",
            },
            {
                "note_id": "n2",
                "title": "相机推荐",
                "text": "佳能 EOS R6 和索尼 A7M4 都有人推荐，戴森 V12 也顺带提到",
                "url": "https://www.zhihu.com/question/2/answer/2",
                "captured_at": "2026-09-19T00:00:00+00:00",
            },
        ]
        result = await extract_models(notes, top_k=10)
        names = {item["model"] for item in result["models"]}
        self.assertIn("索尼WH-1000XM5", names)
        self.assertIn("Bose QC45", names)
        self.assertIn("佳能EOS R6", names)
        self.assertIn("索尼A7M4", names)
        self.assertIn("戴森V12", names)
        self.assertTrue(all(item["evidence_urls"] for item in result["models"]))

    def test_matches_model_in_commerce_title(self):
        self.assertTrue(_matches_model("索尼WH-1000XM5", "Sony WH-1000XM5 Wireless Noise Canceling"))
        self.assertTrue(_matches_model("Bose QC45", "Bose QC45 Bluetooth Headphones"))
        self.assertFalse(_matches_model("索尼WH-1000XM5", "Sony WH-CH720N Headphones"))


class ZhihuUserActionTests(unittest.TestCase):
    def test_not_logged_in_is_blocking_user_action(self):
        class Execution:
            error_details = {
                "zhihu_search": {
                    "step_id": "zhihu_search",
                    "tool": "zhihu_search_feeds",
                    "critical": True,
                    "code": "ZHIHU_NOT_LOGGED_IN",
                }
            }

        self.assertEqual(_user_action_error_codes(Execution()), ["ZHIHU_NOT_LOGGED_IN"])

    def test_search_error_is_not_blocking_user_action(self):
        class Execution:
            error_details = {
                "zhihu_search": {
                    "step_id": "zhihu_search",
                    "tool": "zhihu_search_feeds",
                    "critical": True,
                    "code": "ZHIHU_SEARCH_ERROR",
                }
            }

        self.assertEqual(_user_action_error_codes(Execution()), [])


if __name__ == "__main__":
    unittest.main()
