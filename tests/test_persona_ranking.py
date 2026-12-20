import unittest

from evipick_agent.persona.ranking import (
    DIMENSIONS,
    PERSONAS,
    build_candidate_pool,
    get_persona,
    list_personas,
    rank_for_persona,
    recommend_for_persona,
    score_candidates,
)


def _item(sku_id, title, price, **extra):
    data = {
        "sku_id": sku_id,
        "title": title,
        "current_price_cents": price,
        "currency": "USD",
        "condition": "New",
        "seller_feedback_percentage": "99.8",
    }
    data.update(extra)
    return data


def _detail(brand, model, storage, color="Black", condition="New"):
    return {
        "title": "",
        "brand": brand,
        "color": color,
        "condition": condition,
        "aspects": {
            "Brand": brand,
            "Model": model,
            "Storage Capacity": storage,
            "Color": color,
        },
    }


class PersonaDefinitionTests(unittest.TestCase):
    def test_ten_personas_with_full_weight_vectors(self):
        self.assertEqual(len(list_personas()), 10)
        for persona in PERSONAS.values():
            self.assertEqual(set(persona.weights), set(DIMENSIONS))
            for dim, weight in persona.weights.items():
                self.assertGreaterEqual(weight, 0)
                self.assertLessEqual(weight, 10)

    def test_unknown_persona_raises(self):
        with self.assertRaises(KeyError):
            get_persona("not-exist")


class CandidatePoolTests(unittest.TestCase):
    def test_filters_over_budget_and_missing_price(self):
        items = [
            _item("a", "iPhone 15", 50000),
            _item("b", "iPhone 15", 90000),
            _item("c", "iPhone 15", None),
        ]
        pool = build_candidate_pool(items, budget_max_cents=80000)
        self.assertEqual([it["sku_id"] for it in pool["items"]], ["a"])
        reasons = {entry["sku_id"]: entry["reason"] for entry in pool["removed"]}
        self.assertEqual(reasons["b"], "over_budget")
        self.assertEqual(reasons["c"], "missing_price")

    def test_dedupes_duplicate_sku_and_same_model_keeping_cheapest(self):
        items = [
            _item("a1", "iPhone 15 128GB Blue", 59999),
            _item("a2", "iPhone 15 128GB Blue", 61999),
            _item("a1", "iPhone 15 128GB Blue", 59999),
        ]
        details = {
            "a1": _detail("Apple", "iPhone 15", "128GB", "Blue"),
            "a2": _detail("Apple", "iPhone 15", "128GB", "Blue"),
        }
        pool = build_candidate_pool(items, details=details)
        self.assertEqual([it["sku_id"] for it in pool["items"]], ["a1"])
        reasons = sorted(entry["reason"] for entry in pool["removed"])
        self.assertEqual(reasons, ["duplicate_sku", "same_model_duplicate"])

    def test_same_model_different_color_is_deduped_but_different_storage_kept(self):
        items = [
            _item("a1", "iPhone 15 256GB Black", 79999),
            _item("a2", "iPhone 15 256GB Blue", 75999),
            _item("a3", "iPhone 15 128GB Blue", 59999),
        ]
        details = {
            "a1": _detail("Apple", "iPhone 15", "256GB", "Black"),
            "a2": _detail("Apple", "iPhone 15", "256GB", "Blue"),
            "a3": _detail("Apple", "iPhone 15", "128GB", "Blue"),
        }
        pool = build_candidate_pool(items, details=details)
        self.assertEqual(sorted(it["sku_id"] for it in pool["items"]), ["a2", "a3"])

    def test_model_family_limit_keeps_lowest_and_highest_price(self):
        items = [
            _item("a1", "iPhone 15 128GB", 59999),
            _item("a2", "iPhone 15 256GB", 79999),
            _item("a3", "iPhone 15 512GB", 99999),
        ]
        details = {
            "a1": _detail("Apple", "iPhone 15", "128GB"),
            "a2": _detail("Apple", "iPhone 15", "256GB"),
            "a3": _detail("Apple", "iPhone 15", "512GB"),
        }
        pool = build_candidate_pool(items, details=details, max_per_model_family=2)
        self.assertEqual(sorted(it["sku_id"] for it in pool["items"]), ["a1", "a3"])
        reasons = [entry["reason"] for entry in pool["removed"]]
        self.assertEqual(reasons, ["model_family_limit"])


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            _item("a", "iPhone 15 256GB", 79999),
            _item("b", "iPhone 15 128GB", 59999),
            _item("c", "iPhone 14 128GB", 52999),
            _item("d", "iPhone 13 128GB", 49999),
            _item("e", "iPhone 11 128GB", 39999),
        ]
        self.details = {
            "a": _detail("Apple", "iPhone 15", "256GB"),
            "b": _detail("Apple", "iPhone 15", "128GB"),
            "c": _detail("Apple", "iPhone 14", "128GB"),
            "d": _detail("Apple", "iPhone 13", "128GB"),
            "e": _detail("Apple", "iPhone 11", "128GB"),
        }

    def test_deterministic_dimensions(self):
        scores = score_candidates(self.items, details=self.details)
        # 性能：iPhone 15 256GB 最高，iPhone 11 最低
        self.assertEqual(scores["a"]["performance"], 10.0)
        self.assertEqual(scores["e"]["performance"], 0.0)
        self.assertGreater(scores["a"]["performance"], scores["b"]["performance"])
        self.assertGreater(scores["b"]["performance"], scores["c"]["performance"])
        # 性价比：越便宜越高
        self.assertEqual(scores["e"]["cost_performance"], 10.0)
        self.assertEqual(scores["a"]["cost_performance"], 0.0)
        # 品牌品质：品牌 + 成色 + 好评
        self.assertEqual(scores["a"]["brand_quality"], 10.0)

    def test_llm_dimensions_default_neutral_and_accept_injected_scores(self):
        baseline = score_candidates(self.items, details=self.details)
        for dim in ("experience_reputation", "imaging", "design"):
            self.assertEqual(baseline["a"][dim], 5.0)

        llm_scores = {
            "a": {"imaging": 10, "experience_reputation": 8, "design": 8},
            "c": {"imaging": 6},
        }
        scored = score_candidates(self.items, details=self.details, llm_scores=llm_scores)
        self.assertEqual(scored["a"]["imaging"], 10.0)
        self.assertEqual(scored["a"]["experience_reputation"], 8.0)
        self.assertEqual(scored["c"]["imaging"], 6.0)
        self.assertEqual(scored["e"]["imaging"], 5.0)


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            _item("a", "iPhone 15 256GB", 79999),
            _item("b", "iPhone 15 128GB", 59999),
            _item("c", "iPhone 14 128GB", 52999),
            _item("d", "iPhone 13 128GB", 49999),
            _item("e", "iPhone 11 128GB", 39999),
        ]
        self.details = {
            "a": _detail("Apple", "iPhone 15", "256GB"),
            "b": _detail("Apple", "iPhone 15", "128GB"),
            "c": _detail("Apple", "iPhone 14", "128GB"),
            "d": _detail("Apple", "iPhone 13", "128GB"),
            "e": _detail("Apple", "iPhone 11", "128GB"),
        }

    def test_jike_prefers_highest_performance(self):
        result = recommend_for_persona("jike", self.items, details=self.details)
        self.assertEqual(result["recommendations"][0]["sku_id"], "a")
        self.assertEqual(len(result["recommendations"]), 3)

    def test_laoluo_prefers_value_over_flagship(self):
        result = recommend_for_persona("laoluo", self.items, details=self.details)
        self.assertEqual(result["recommendations"][0]["sku_id"], "d")
        self.assertNotEqual(result["recommendations"][0]["sku_id"], "a")

    def test_dami_follows_injected_imaging_scores(self):
        llm_scores = {"c": {"imaging": 10.0}}
        result = recommend_for_persona(
            "dami", self.items, details=self.details, llm_scores=llm_scores
        )
        self.assertEqual(result["recommendations"][0]["sku_id"], "c")

    def test_role_changes_order_but_not_candidate_pool(self):
        jike = recommend_for_persona("jike", self.items, details=self.details)
        laoluo = recommend_for_persona("laoluo", self.items, details=self.details)
        self.assertEqual(
            sorted(it["sku_id"] for it in jike["pool"]["items"]),
            sorted(it["sku_id"] for it in laoluo["pool"]["items"]),
        )
        self.assertNotEqual(
            jike["recommendations"][0]["sku_id"],
            laoluo["recommendations"][0]["sku_id"],
        )

    def test_top_n_limited_by_available_candidates(self):
        result = recommend_for_persona(
            "jike", self.items[:2], details=self.details, top_n=3
        )
        self.assertEqual(len(result["recommendations"]), 2)
        self.assertEqual([r["rank"] for r in result["recommendations"]], [1, 2])

    def test_rank_returns_empty_without_items(self):
        self.assertEqual(rank_for_persona("jike", [], {}), [])


if __name__ == "__main__":
    unittest.main()
