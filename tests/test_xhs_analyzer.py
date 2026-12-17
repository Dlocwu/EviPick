import json
import unittest

from evipick_agent.llm.xhs_analyzer import LLMXHSEvidenceAnalyzer
from evipick_agent.models import Goal, Intent


class CapturingProvider:
    provider_name = "deepseek"
    model = "test-xhs-analysis"

    def __init__(self, response):
        self.response = response
        self.payload = None

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.payload = json.loads(messages[-1].content)
        return self.response


class XHSAnalyzerTests(unittest.IsolatedAsyncioTestCase):
    async def test_selects_only_cited_candidates_and_preserves_links(self):
        provider = CapturingProvider(
            {
                "recommendations": [
                    {
                        "model": "联想拯救者 Y9000P",
                        "fit_reason": "多篇游戏场景笔记提到性能表现，符合用户用途。",
                        "pros": ["性能释放较积极"],
                        "cons": ["机身偏重"],
                        "evidence_note_ids": ["n2", "missing"],
                        "confidence": 0.82,
                    },
                    {
                        "model": "模型编造的电脑",
                        "fit_reason": "不存在",
                        "pros": [],
                        "cons": [],
                        "evidence_note_ids": ["n1"],
                        "confidence": 1,
                    },
                ],
                "summary": "优先选择适合游戏的型号。",
            }
        )
        analysis = await LLMXHSEvidenceAnalyzer(provider).analyze(
            Goal(
                "预算一万买游戏本",
                Intent.PRODUCT_RECOMMEND,
                category="游戏本",
                keyword="游戏本",
                budget_max_cents=1000000,
                features=["游戏"],
            ),
            [
                {
                    "note_id": "n1",
                    "title": "横评",
                    "text": "天选 5 Pro 更轻。",
                    "url": "https://www.xiaohongshu.com/explore/n1",
                },
                {
                    "note_id": "n2",
                    "title": "游戏测试",
                    "text": "拯救者 Y9000P 性能不错，但比较重。",
                    "url": "https://www.xiaohongshu.com/explore/n2",
                },
            ],
            [
                {
                    "model": "华硕天选 5 Pro",
                    "mention_count": 1,
                    "evidence_urls": ["https://www.xiaohongshu.com/explore/n1"],
                },
                {
                    "model": "联想拯救者 Y9000P",
                    "mention_count": 1,
                    "evidence_urls": ["https://www.xiaohongshu.com/explore/n2"],
                },
            ],
        )
        self.assertEqual([item["model"] for item in analysis.models], ["联想拯救者 Y9000P"])
        self.assertEqual(analysis.models[0]["evidence_note_ids"], ["n2"])
        self.assertEqual(
            analysis.models[0]["evidence_urls"],
            ["https://www.xiaohongshu.com/explore/n2"],
        )
        self.assertEqual(provider.payload["top_k"], 3)

    async def test_rejects_recommendations_without_real_citations(self):
        provider = CapturingProvider(
            {
                "recommendations": [
                    {
                        "model": "联想拯救者 Y9000P",
                        "fit_reason": "适合游戏",
                        "pros": [],
                        "cons": [],
                        "evidence_note_ids": ["not-real"],
                        "confidence": 0.9,
                    }
                ],
                "summary": "",
            }
        )
        with self.assertRaisesRegex(ValueError, "valid cited"):
            await LLMXHSEvidenceAnalyzer(provider).analyze(
                Goal("买电脑", Intent.PRODUCT_RECOMMEND, keyword="电脑"),
                [
                    {
                        "note_id": "n1",
                        "title": "电脑",
                        "text": "联想拯救者 Y9000P",
                        "url": "https://www.xiaohongshu.com/explore/n1",
                    }
                ],
                [
                    {
                        "model": "联想拯救者 Y9000P",
                        "evidence_urls": ["https://www.xiaohongshu.com/explore/n1"],
                    }
                ],
            )


if __name__ == "__main__":
    unittest.main()
