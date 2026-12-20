import unittest

from evipick_agent.core.agent import _candidate_consistency_issues
from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.llm.response_verifier import LLMResponseVerifier
from evipick_agent.core.models import (
    Answer,
    Goal,
    Intent,
)
from evipick_agent.persona.ranking import build_candidate_pool
from evipick_agent.core.deterministic_verifier import Verifier


def _evidence():
    evidence = EvidenceStore()
    evidence.add("search", "commerce_search", {
        "items": [
            {
                "sku_id": "a",
                "title": "iphone 14 pro",
                "current_price_cents": 49900,
                "currency": "USD",
            },
            {
                "sku_id": "b",
                "title": "Apple iPhone 13 128GB Midnight",
                "current_price_cents": 49999,
                "currency": "USD",
            },
        ],
    })
    return evidence


class VerifierHardeningTests(unittest.TestCase):
    def test_case_insensitive_mentions_bind_price(self):
        answer = Answer(
            "1. **iPhone 14 Pro**\n   eBay 刊登价 USD 499.00\n\n"
            "2. **Apple iPhone 13 128GB Midnight**\n   USD 499.99"
        )
        verdict = Verifier().check(answer, _evidence())
        self.assertTrue(verdict.passed, [i.code for i in verdict.issues])

    def test_mismatched_price_still_rejected(self):
        answer = Answer("1. **iPhone 14 Pro**\n   USD 499.99")
        verdict = Verifier().check(answer, _evidence())
        self.assertFalse(verdict.passed)

    def test_budget_restatement_is_not_checked_as_product_price(self):
        answer = Answer(
            "按你的预算（600 美元以内），在 eBay 上筛到：\n"
            "1. **iPhone 14 Pro** — USD 499.00\n"
            "2. **Apple iPhone 13 128GB Midnight** — USD 499.99"
        )
        verdict = Verifier().check(answer, _evidence())
        self.assertTrue(verdict.passed, [i.code for i in verdict.issues])

    def test_budget_without_keyword_before_is_still_recognized(self):
        answer = Answer(
            "按影像偏好来排，600 美元以内这三款可以重点看：\n"
            "1. **iPhone 14 Pro** — USD 499.00"
        )
        verdict = Verifier().check(answer, _evidence())
        self.assertTrue(verdict.passed, [i.code for i in verdict.issues])

    def test_budget_with_approx_word_is_not_checked_as_product_price(self):
        answer = Answer(
            "600 美元左右的预算里，这几款可以先看：\n"
            "1. **iPhone 14 Pro** — USD 499.00"
        )
        verdict = Verifier().check(answer, _evidence())
        self.assertTrue(verdict.passed, [i.code for i in verdict.issues])

    def test_budget_restatement_does_not_mask_fake_product_price(self):
        answer = Answer("预算 600 美元以内。\n1. **iPhone 14 Pro** — USD 588.00")
        verdict = Verifier().check(answer, _evidence())
        self.assertFalse(verdict.passed)

    def test_unique_model_short_name_binds_price(self):
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {"items": [
            {"sku_id": "a", "title": "Apple iPhone 12 128GB Blue", "current_price_cents": 44999, "currency": "USD"},
            {"sku_id": "b", "title": "Apple iPhone 13 128GB Midnight", "current_price_cents": 49999, "currency": "USD"},
        ]})
        evidence.add("details", "commerce_offer_details", {
            "prices": {},
            "details": {
                "a": {"title": "Apple iPhone 12 128GB Blue", "aspects": {"Model": "iPhone 12"}},
                "b": {"title": "Apple iPhone 13 128GB Midnight", "aspects": {"Model": "iPhone 13"}},
            },
        })
        verdict = Verifier().check(Answer("iPhone 12 是首选 — USD 449.99"), evidence)
        self.assertTrue(verdict.passed, [i.code for i in verdict.issues])

    def test_price_difference_between_evidence_products_is_allowed(self):
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {"items": [
            {"sku_id": "a", "title": "iQOO Neo10 256GB", "current_price_cents": 279900, "currency": "CNY"},
            {"sku_id": "b", "title": "Redmi K80 256GB", "current_price_cents": 249900, "currency": "CNY"},
        ]})
        verdict = Verifier().check(Answer(
            "优先推荐 iQOO Neo10，2799 元。另一个备选是 Redmi K80，2499 元，比 iQOO Neo10 省 300 元。"
        ), evidence)
        self.assertTrue(verdict.passed, [i.code for i in verdict.issues])

    def test_fake_price_difference_is_still_rejected(self):
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {"items": [
            {"sku_id": "a", "title": "iQOO Neo10 256GB", "current_price_cents": 279900, "currency": "CNY"},
            {"sku_id": "b", "title": "Redmi K80 256GB", "current_price_cents": 249900, "currency": "CNY"},
        ]})
        verdict = Verifier().check(Answer(
            "优先推荐 iQOO Neo10，2799 元。另一个备选是 Redmi K80，2499 元，比 iQOO Neo10 省 400 元。"
        ), evidence)
        self.assertFalse(verdict.passed)

    def test_shared_model_short_name_is_not_used_for_binding(self):
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {"items": [
            {"sku_id": "a", "title": "Apple iPhone 15 128GB Blue", "current_price_cents": 59999, "currency": "USD"},
            {"sku_id": "b", "title": "Apple iPhone 15 256GB Black", "current_price_cents": 69999, "currency": "USD"},
        ]})
        evidence.add("details", "commerce_offer_details", {
            "prices": {},
            "details": {
                "a": {"aspects": {"Model": "iPhone 15"}},
                "b": {"aspects": {"Model": "iPhone 15"}},
            },
        })
        verdict = Verifier().check(Answer("iPhone 15 — USD 599.99"), evidence)
        self.assertFalse(verdict.passed)


class ResponseVerifierPersonaTests(unittest.IsolatedAsyncioTestCase):
    async def test_persona_passed_to_prompt_and_payload(self):
        provider = _RecordingProvider()
        persona = {
            "persona_id": "dami",
            "name": "大米",
            "tagline": "手机影像，客观不吹不黑",
            "catchphrase": "手机影像，看实测样张",
            "weights": {"imaging": 10, "performance": 7},
            "ranked": [{"rank": 1, "sku_id": "a", "title": "iPhone 14 Pro"}],
        }
        await LLMResponseVerifier(provider).verify(
            Goal("推荐手机", Intent.PRODUCT_RECOMMEND),
            _evidence(),
            Answer("草稿"),
            "final",
            persona=persona,
        )
        system_prompt = provider.messages[0].content
        payload = provider.messages[1].content
        self.assertIn("persona", payload)
        self.assertIn('"persona_id":"dami"', payload)
        self.assertIn("保留该角色的口吻", system_prompt)
        self.assertIn("persona.ranked", system_prompt)


class _RecordingProvider:
    provider_name = "test"
    model = "test-model"

    def __init__(self):
        self.messages = None

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.messages = messages
        return {
            "verification_decision": "accept",
            "reason": "ok",
            "issues": [],
            "revised_answer": None,
        }


class CandidatePoolRiskFilterTests(unittest.TestCase):
    def test_locked_item_is_removed(self):
        items = [
            {"sku_id": "locked", "title": "Apple iPhone 17 Pro Max 512GB Orange LOCKED Verizon", "current_price_cents": 49999},
            {"sku_id": "ok", "title": "Apple iPhone 14 128GB Midnight", "current_price_cents": 52999},
        ]
        pool = build_candidate_pool(items)
        kept = {item["sku_id"] for item in pool["items"]}
        self.assertEqual(kept, {"ok"})
        reasons = {entry["sku_id"]: entry["reason"] for entry in pool["removed"]}
        self.assertIn("locked", reasons["locked"])

    def test_price_anomaly_item_is_removed(self):
        items = [
            {"sku_id": "cheap", "title": "Apple iPhone 15 256GB Black", "current_price_cents": 5000},
            {"sku_id": "a", "title": "Apple iPhone 14 128GB Midnight", "current_price_cents": 52999},
            {"sku_id": "b", "title": "Apple iPhone 13 128GB Midnight", "current_price_cents": 49999},
        ]
        pool = build_candidate_pool(items)
        kept = {item["sku_id"] for item in pool["items"]}
        self.assertNotIn("cheap", kept)
        reasons = {entry["sku_id"]: entry["reason"] for entry in pool["removed"]}
        self.assertIn("price_anomaly", reasons["cheap"])

    def test_defective_item_is_removed(self):
        items = [
            {"sku_id": "broken", "title": "iPhone 13 128GB for parts only", "current_price_cents": 49999},
            {"sku_id": "ok", "title": "iPhone 13 128GB Midnight", "current_price_cents": 49999},
        ]
        pool = build_candidate_pool(items)
        kept = {item["sku_id"] for item in pool["items"]}
        self.assertEqual(kept, {"ok"})


class CandidateConsistencyTests(unittest.TestCase):
    def _evidence(self):
        evidence = EvidenceStore()
        evidence.add("search", "commerce_search", {
            "items": [
                {"sku_id": "a", "title": "iphone 14 pro", "current_price_cents": 49900},
                {"sku_id": "b", "title": "Apple iPhone 12 128GB Blue", "current_price_cents": 44999},
                {"sku_id": "c", "title": "Apple iPhone 13 128GB Midnight", "current_price_cents": 49999},
                {"sku_id": "d", "title": "Apple iPhone 11 128GB Black", "current_price_cents": 39999},
            ],
        })
        return evidence

    def _persona(self):
        return {
            "name": "大米",
            "ranked": [
                {"rank": 1, "sku_id": "a", "title": "iphone 14 pro"},
                {"rank": 2, "sku_id": "b", "title": "Apple iPhone 12 128GB Blue"},
                {"rank": 3, "sku_id": "c", "title": "Apple iPhone 13 128GB Midnight"},
            ],
        }

    def test_ranked_mentions_pass(self):
        issues = _candidate_consistency_issues(
            "1. iPhone 14 Pro — USD 499.00\n2. Apple iPhone 12 128GB Blue",
            self._evidence(),
            self._persona(),
        )
        self.assertEqual(issues, [])

    def test_unranked_candidate_is_rejected(self):
        issues = _candidate_consistency_issues(
            "1. iPhone 14 Pro\n2. Apple iPhone 11 128GB Black — USD 399.99",
            self._evidence(),
            self._persona(),
        )
        self.assertEqual([i.code for i in issues], ["OFF_CANDIDATE_PRODUCT"])

    def test_answer_without_ranked_products_is_rejected(self):
        issues = _candidate_consistency_issues(
            "给你一些建议，先看看预算。", self._evidence(), self._persona()
        )
        self.assertEqual([i.code for i in issues], ["CANDIDATE_MISMATCH"])


if __name__ == "__main__":
    unittest.main()
