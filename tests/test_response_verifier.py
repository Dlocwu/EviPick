import unittest

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.llm.response_verifier import LLMResponseVerifier
from evipick_agent.core.models import (
    Answer,
    Goal,
    Intent,
)
from evipick_agent.core.deterministic_verifier import Verifier
from evipick_agent.tools import build_mock_registry


class VerificationProvider:
    provider_name = "deepseek"
    model = "verification-test"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.calls += 1
        return self.responses.pop(0)


class RecordingRuleVerifier(Verifier):
    calls = 0
    def check(self, draft, evidence):
        self.calls += 1
        return super().check(draft, evidence)


class FailingVerificationProvider:
    provider_name = "deepseek"
    model = "verification-test"

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        raise ValueError("invalid response verification decision")


class ResponseVerifierTests(unittest.IsolatedAsyncioTestCase):
    async def test_llm_can_rewrite_final_answer(self):
        provider = VerificationProvider(
            [
                {
                    "verification_decision": "rewrite",
                    "reason": "草稿包含无证据价格。",
                    "issues": ["价格无来源"],
                    "revised_answer": "当前证据不足以给出可靠价格。",
                }
            ]
        )
        review = await LLMResponseVerifier(provider).verify(
            Goal("推荐耳机", Intent.PRODUCT_RECOMMEND, category="耳机"),
            EvidenceStore(),
            Answer("只要 ¥1.00"),
            "final",
        )
        self.assertEqual(review.decision, "rewrite")
        self.assertNotIn("¥1.00", review.revised_answer)

    async def test_invalid_json_shape_is_retried(self):
        provider = VerificationProvider(
            [
                {"answer": "不是检验结果"},
                {
                    "verification_decision": "accept",
                    "reason": "回复符合 Goal。",
                    "issues": [],
                    "revised_answer": None,
                },
            ]
        )
        review = await LLMResponseVerifier(provider).verify(
            Goal("你好", Intent.OPEN_ENDED),
            EvidenceStore(),
            Answer("你好，有什么可以帮你？"),
            "conversation",
        )
        self.assertEqual(review.decision, "accept")
        self.assertEqual(provider.calls, 2)

    async def test_provider_json_object_envelope_is_normalized(self):
        provider = VerificationProvider(
            [
                {
                    "type": "json_object",
                    "content": {
                        "type": "rewrite",
                        "reason": "补充能力边界。",
                        "revised_answer": "你好，我可以帮你研究和比较商品。",
                    },
                }
            ]
        )

        review = await LLMResponseVerifier(provider).verify(
            Goal("你好", Intent.OPEN_ENDED),
            EvidenceStore(),
            Answer("你好"),
            "conversation",
        )

        self.assertEqual(review.decision, "rewrite")
        self.assertEqual(review.issues, [])

    async def test_verifier_error_falls_back_to_rule_verification(self):
        agent = EviPickAgent(
            build_mock_registry(),
            llm_provider=FailingVerificationProvider(),
        )

        draft, verdict, trace = await agent._verify_response(
            Goal("你好", Intent.OPEN_ENDED),
            EvidenceStore(),
            Answer("你好，有什么可以帮你？"),
            "run",
            "conversation",
        )

        self.assertTrue(verdict.passed)
        self.assertEqual(draft.text, "你好，有什么可以帮你？")
        self.assertEqual(trace["source"], "rule_fallback_after_llm_error")
        self.assertEqual(trace["decision"], "accept")

    async def test_agent_llm_mode_also_calls_rule_verifier(self):
        provider = VerificationProvider(
            [
                {
                    "verification_decision": "accept",
                    "reason": "回复与当前 Goal 一致。",
                    "issues": [],
                    "revised_answer": None,
                }
            ]
        )
        agent = EviPickAgent(
            build_mock_registry(),
            verifier=RecordingRuleVerifier(),
            llm_provider=provider,
        )

        draft, verdict, trace = await agent._verify_response(
            Goal("你好", Intent.OPEN_ENDED),
            EvidenceStore(),
            Answer("你好，有什么可以帮你？"),
            "run",
            "conversation",
        )

        self.assertTrue(verdict.passed)
        self.assertEqual(draft.text, "你好，有什么可以帮你？")
        self.assertEqual(trace["source"], "llm")
        self.assertEqual(agent.verifier.calls, 1)
