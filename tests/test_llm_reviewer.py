import unittest

from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.llm.decision_reviewer import LLMDecisionReviewer
from evipick_agent.core.models import (
    Goal,
    Intent,
    Plan,
)


class FakeReviewProvider:
    provider_name = "deepseek"
    model = "fake"

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        return {
            "type": "accept",
            "decision": "accept",
            "reasoning": "候选中已有商品覆盖用户需求。",
            "recommended_sku_id": "KB-002",
        }


class ReviewerTests(unittest.IsolatedAsyncioTestCase):
    async def test_normalizes_deepseek_non_strict_review_shape(self):
        review = await LLMDecisionReviewer(FakeReviewProvider()).review(
            Goal("推荐键盘", Intent.PRODUCT_RECOMMEND, keyword="键盘"),
            Plan([]),
            EvidenceStore(),
            {},
        )
        self.assertEqual(review.decision, "accept")
        self.assertIn("覆盖", review.reason)
        self.assertEqual(review.missing_requirements, [])


if __name__ == "__main__":
    unittest.main()
