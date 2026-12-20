import unittest

from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.llm.answer_reporter import AnswerContext, LLMAnswerReporter
from evipick_agent.core.models import (
    Goal,
    Intent,
    TimingScore,
)


class FakeAnswerProvider:
    provider_name = "deepseek"
    model = "answer-test"

    def __init__(self):
        self.messages = None

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.messages = messages
        return {
            "answer": "推荐候选 A，eBay 刊登价为 ¥99.00。",
            "timing_conclusion": None,
        }


class AnswerReporterTests(unittest.IsolatedAsyncioTestCase):
    async def test_generates_answer_from_bounded_evidence(self):
        provider = FakeAnswerProvider()
        evidence = EvidenceStore()
        evidence.add(
            "search",
            "commerce_search",
            {
                "items": [
                    {
                        "sku_id": "1",
                        "title": "候选 A",
                        "current_price_cents": 9900,
                        "material_url": "https://www.ebay.com/itm/1",
                    }
                ]
            },
        )
        answer = await LLMAnswerReporter(provider, "共享 Agent 规则").create(
            Goal("推荐耳机", Intent.PRODUCT_RECOMMEND, category="耳机"),
            evidence,
            AnswerContext(stage="final"),
        )
        self.assertIn("¥99.00", answer.text)
        self.assertIn("共享 Agent 规则", provider.messages[0].content)
        self.assertIn("material_url", provider.messages[1].content)

    async def test_copies_timing_conclusion(self):
        class TimingProvider(FakeAnswerProvider):
            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                return {"answer": "建议等待。", "timing_conclusion": "wait"}

        evidence = EvidenceStore()
        evidence.add("timing", "commerce_price_history", {"timing_score": "wait"})
        answer = await LLMAnswerReporter(TimingProvider()).create(
            Goal("现在买吗", Intent.TIMING_ADVICE), evidence
        )
        self.assertEqual(answer.timing_conclusion, TimingScore.WAIT)

    async def test_persona_prompt_and_payload_injected(self):
        provider = FakeAnswerProvider()
        evidence = EvidenceStore()
        evidence.add(
            "search",
            "commerce_search",
            {"items": [{"sku_id": "1", "title": "候选 A", "current_price_cents": 9900}]},
        )
        persona = {
            "persona_id": "dami",
            "name": "大米",
            "tagline": "手机影像，客观不吹不黑",
            "catchphrase": "手机影像，看实测样张",
            "voice": "像跟朋友聊手机，口语化、有态度，先给结论再拆理由。",
            "weights": {"imaging": 10, "performance": 7},
            "ranked": [{"rank": 1, "sku_id": "1", "title": "候选 A"}],
        }
        await LLMAnswerReporter(provider).create(
            Goal("推荐拍照手机", Intent.PRODUCT_RECOMMEND, category="手机"),
            evidence,
            AnswerContext(stage="final", persona=persona),
        )
        system_prompt = provider.messages[0].content
        self.assertIn("「大米」", system_prompt)
        self.assertIn("手机影像，看实测样张", system_prompt)
        self.assertIn("像跟朋友聊手机", system_prompt)
        self.assertIn("自证式免责声明", system_prompt)
        self.assertIn("影像创作", system_prompt)
        self.assertIn("依次为：候选 A", system_prompt)
        payload = provider.messages[1].content
        self.assertIn('"persona"', payload)
        self.assertIn('"persona_id":"dami"', payload)
        self.assertIn('"voice"', payload)

    async def test_no_persona_keeps_prompt_unchanged(self):
        provider = FakeAnswerProvider()
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {"items": []})
        await LLMAnswerReporter(provider).create(
            Goal("推荐耳机", Intent.PRODUCT_RECOMMEND, category="耳机"),
            evidence,
            AnswerContext(stage="final"),
        )
        self.assertNotIn("带货博主角色", provider.messages[0].content)
        self.assertNotIn('"persona"', provider.messages[1].content)

    async def test_rewrite_receives_verifier_feedback(self):
        class RewriteProvider(FakeAnswerProvider):
            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.messages = messages
                return {
                    "answer": "当前证据只支持候选 A，不再展示无来源价格。",
                    "timing_conclusion": None,
                }

        from evipick_agent.core.models import Answer, Issue

        provider = RewriteProvider()
        rewritten = await LLMAnswerReporter(provider).rewrite(
            Goal("推荐耳机", Intent.PRODUCT_RECOMMEND, category="耳机"),
            EvidenceStore(),
            Answer("只要 ¥1.00"),
            [Issue("UNTRACEABLE_PRICE", "BLOCK", "1.00")],
        )
        self.assertNotIn("¥1.00", rewritten.text)
        self.assertIn("UNTRACEABLE_PRICE", provider.messages[-1].content)


if __name__ == "__main__":
    unittest.main()
