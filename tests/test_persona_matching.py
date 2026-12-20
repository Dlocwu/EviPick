import unittest

from evipick_agent.persona.matching import (
    COLD_START_QUESTIONS,
    UserProfile,
    apply_events,
    apply_tag_selection,
    apply_text,
    detect_category,
    extract_tendency,
    infer_price_sensitivity,
    match_personas,
    needs_cold_start_questions,
)


class TendencyExtractionTests(unittest.TestCase):
    def test_keywords_map_to_tendency_dimensions(self):
        scores = extract_tendency("预算4000买手机，拍照好一点，性价比也要高")
        self.assertEqual(scores["imaging"], 2.0)
        self.assertEqual(scores["cost_performance"], 2.0)
        self.assertEqual(scores["performance"], 0.0)

    def test_keyword_hits_capped_per_dimension(self):
        scores = extract_tendency("划算 便宜 性价比 值不值 省钱 低价 折扣 实惠")
        self.assertEqual(scores["cost_performance"], 10.0)

    def test_detect_category(self):
        self.assertEqual(detect_category("想买个降噪耳机"), "耳机")
        self.assertEqual(detect_category("游戏本推荐"), "笔记本")
        self.assertIsNone(detect_category("帮我看看买什么"))

    def test_infer_price_sensitivity(self):
        self.assertEqual(infer_price_sensitivity(100000, "手机"), "high")
        self.assertEqual(infer_price_sensitivity(400000, "手机"), "medium")
        self.assertEqual(infer_price_sensitivity(700000, "手机"), "low")
        self.assertEqual(infer_price_sensitivity(700000, "笔记本"), "medium")


class ProfileTests(unittest.TestCase):
    def test_tag_selection_adds_five_per_tag(self):
        profile = apply_tag_selection(UserProfile(), ["划算", "拍照"])
        self.assertEqual(profile.tendency["cost_performance"], 5.0)
        self.assertEqual(profile.tendency["imaging"], 5.0)

    def test_apply_text_sets_tendency_and_category(self):
        profile = apply_text(UserProfile(), "预算4000买手机，拍照好一点")
        self.assertEqual(profile.category, "手机")
        self.assertEqual(profile.tendency["imaging"], 2.0)

    def test_events_accumulate_with_decay_and_caps(self):
        events = [
            {"type": "favorite", "persona_id": "jike", "days_ago": 10},
            {"type": "select_persona", "persona_id": "jike", "days_ago": 12},
            {"type": "followup", "text": "这台散热怎么样 跑分多少", "days_ago": 20},
            {"type": "preference", "dimension": "imaging", "days_ago": 45},
            {"type": "like", "persona_id": "dami", "days_ago": 120},
        ]
        profile = apply_events(UserProfile(), events)
        # 极客主导维度=performance：favorite +3、select_persona +3、followup 关键词命中 +4 → 封顶 10
        self.assertEqual(profile.tendency["performance"], 10.0)
        # 45 天前偏好衰减一半：5 * 0.5
        self.assertEqual(profile.tendency["imaging"], 2.5)
        # 120 天前行为忽略
        self.assertEqual(profile.tendency["cost_performance"], 0.0)
        self.assertEqual(profile.selected_persona_id, "jike")

    def test_view_events_build_category_scores(self):
        profile = apply_events(UserProfile(), [
            {"type": "view", "text": "iPhone 15 详情", "days_ago": 1},
            {"type": "view", "category": "手机", "days_ago": 2},
        ])
        self.assertEqual(profile.category, "手机")
        self.assertGreaterEqual(profile.category_scores["手机"], 2.0)


class MatchingTests(unittest.TestCase):
    def test_imaging_profile_ranks_imaging_personas_first(self):
        profile = apply_text(UserProfile(), "想买手机，拍照要好的")
        matches = match_personas(profile, top_n=5)
        self.assertEqual(len(matches), 5)
        top_two = {entry["persona_id"] for entry in matches[:2]}
        self.assertTrue(top_two & {"dami", "tim"})

    def test_laptop_category_boosts_specialist(self):
        profile = UserProfile(category="笔记本", tendency={"performance": 8.0})
        matches = match_personas(profile, top_n=5)
        self.assertEqual(matches[0]["persona_id"], "zhuwang")

    def test_selected_persona_gets_history_bonus(self):
        base = UserProfile(tendency={"performance": 8.0})
        without_history = match_personas(base, top_n=5)
        with_history = match_personas(
            UserProfile(tendency={"performance": 8.0}, selected_persona_id="xiaobai"),
            top_n=5,
        )
        scores_without = {e["persona_id"]: e["match_score"] for e in without_history}
        scores_with = {e["persona_id"]: e["match_score"] for e in with_history}
        self.assertGreater(scores_with["xiaobai"], scores_without["xiaobai"])

    def test_diversity_keeps_at_least_three_dominant_dimensions(self):
        # 只有性能倾向时，参数党角色（极客/小白/猪王）主导维度都是 performance
        profile = UserProfile(tendency={"performance": 10.0})
        matches = match_personas(profile, top_n=5, min_dominant_coverage=3)
        dominants = {entry["dominant_dimension"] for entry in matches}
        self.assertGreaterEqual(len(dominants), 3)

    def test_match_reasons_are_internal_only(self):
        profile = apply_text(UserProfile(), "拍照好一点")
        matches = match_personas(profile, top_n=5)
        for entry in matches:
            self.assertIn("match_reasons", entry)
            self.assertIn("name", entry)
            self.assertIn("tagline", entry)

    def test_empty_profile_returns_five_diverse_personas(self):
        matches = match_personas(UserProfile(), top_n=5)
        self.assertEqual(len(matches), 5)
        self.assertGreaterEqual(
            len({entry["dominant_dimension"] for entry in matches}), 3
        )


class ColdStartTests(unittest.TestCase):
    def test_vague_request_needs_questions(self):
        profile = UserProfile()
        self.assertTrue(needs_cold_start_questions(profile, "帮我看看买什么"))
        self.assertEqual(len(COLD_START_QUESTIONS), 2)

    def test_clear_request_skips_questions(self):
        profile = UserProfile()
        self.assertFalse(needs_cold_start_questions(profile, "预算4000买手机，拍照好一点"))

    def test_category_and_budget_skip_questions(self):
        profile = UserProfile(category="手机", price_sensitivity="medium")
        self.assertFalse(needs_cold_start_questions(profile, "帮我看看"))

    def test_selected_persona_skips_questions(self):
        profile = UserProfile(selected_persona_id="jike")
        self.assertFalse(needs_cold_start_questions(profile, "帮我看看"))


if __name__ == "__main__":
    unittest.main()
