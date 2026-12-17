import unittest

from evipick_agent.models import Intent
from evipick_agent.router import (
    IntentRouter,
    PolicyRouter,
    extract_budget,
    extract_currency,
    extract_jd_sku,
    extract_platform,
    extract_search_keyword,
    extract_target_price,
    parse_goal,
)


class RouterTests(unittest.TestCase):
    def test_ebay_price_question_extracts_product_keyword(self):
        text = "我想查一下iphone18promax多少钱在ebay上"
        route = IntentRouter().route(text)
        goal = parse_goal(text, route)
        self.assertEqual(route.intent, Intent.PRICE_COMPARE)
        self.assertEqual(goal.keyword, "iphone18promax")

    def setUp(self):
        self.router = IntentRouter()

    def test_foreign_budget_and_monitor_markers_preserve_denomination(self):
        for text,currency in [('预算HK$500','HKD'),('预算A$500','AUD'),('预算C$500','CAD'),('预算500USD以内','USD')]:
            with self.subTest(text=text):
                self.assertEqual(extract_currency(text),currency)
                self.assertEqual(extract_budget(text)[1],50000)
        self.assertEqual(extract_target_price('降到USD 500提醒我'),50000)

    def test_monitor_rule_has_priority(self):
        route = self.router.route("帮我盯着这个耳机，降到 699 提醒我")
        self.assertEqual(route.intent, Intent.PRICE_MONITOR_SET)
        self.assertEqual(extract_target_price("低于 ¥699 提醒我"), 69900)

    def test_negation_does_not_trigger_write_or_timing_intent(self):
        self.assertEqual(
            self.router.route("不要提醒我，只查耳机多少钱").intent,
            Intent.PRICE_COMPARE,
        )
        self.assertEqual(
            self.router.route("我不是问现在买不买，只想查一下价格").intent,
            Intent.PRICE_COMPARE,
        )

    def test_promotion_number_inside_budget_is_not_timing_intent(self):
        self.assertEqual(
            self.router.route("预算618元，推荐蓝牙耳机").intent,
            Intent.PRODUCT_RECOMMEND,
        )

    def test_timing_rule(self):
        self.assertEqual(
            self.router.route("iPhone 16 现在买还是等双十一").intent,
            Intent.TIMING_ADVICE,
        )
        self.assertEqual(
            self.router.route("那现在能买吗？").intent,
            Intent.TIMING_ADVICE,
        )

    def test_recommendation_and_budget(self):
        route = self.router.route("预算1500，推荐安静的机械键盘")
        goal = parse_goal("预算1500，推荐安静的机械键盘", route)
        self.assertEqual(route.intent, Intent.PRODUCT_RECOMMEND)
        self.assertEqual(goal.budget_max_cents, 150000)
        self.assertIn("静音", goal.features)

    def test_unknown_is_open_ended(self):
        self.assertEqual(self.router.route("你好").intent, Intent.OPEN_ENDED)

    def test_action_only_phrases_are_not_product_categories(self):
        for text in ("那直接帮我推荐吧", "直接查询京东", "继续推荐"):
            goal = parse_goal(text, self.router.route(text))
            self.assertIsNone(goal.category, text)

    def test_explicit_xhs_review_routes_to_agent_loop(self):
        route = self.router.route("请帮我查询下小红书，第一款用着怎么样")
        self.assertEqual(route.intent, Intent.PRODUCT_RECOMMEND)
        self.assertEqual(route.mode, "agent_loop")

    def test_generic_product_purchase_extracts_only_product_phrase(self):
        text = "我想买茅台"
        route = self.router.route(text)
        goal = parse_goal(text, route)
        self.assertEqual(route.intent, Intent.PRODUCT_RECOMMEND)
        self.assertEqual(goal.keyword, "茅台")
        self.assertEqual(goal.category, "茅台")
        self.assertEqual(extract_search_keyword("预算3000元，想买一瓶飞天茅台"), "飞天茅台")

    def test_budget_before_purchase_does_not_leak_into_keyword(self):
        text = "预算600美元以内买iPhone"
        goal = parse_goal(text, self.router.route(text))
        self.assertEqual(goal.intent, Intent.PRODUCT_RECOMMEND)
        self.assertEqual(goal.keyword, "iPhone")
        self.assertEqual(goal.category, "iPhone")
        self.assertEqual(goal.budget_max_cents, 60000)

    def test_generic_product_price_and_monitor_phrases_are_removed(self):
        price_text = "飞天茅台什么价？"
        price_goal = parse_goal(price_text, self.router.route(price_text))
        self.assertEqual(price_goal.keyword, "飞天茅台")

        monitor_text = "帮我盯着飞天茅台，降到2000元提醒我"
        monitor_goal = parse_goal(monitor_text, self.router.route(monitor_text))
        self.assertEqual(monitor_goal.keyword, "飞天茅台")
        self.assertEqual(monitor_goal.target_price_cents, 200000)

    def test_unseen_products_do_not_require_a_category_whitelist(self):
        text = "预算3000元，推荐露营帐篷"
        goal = parse_goal(text, self.router.route(text))
        self.assertEqual(goal.intent, Intent.PRODUCT_RECOMMEND)
        self.assertEqual(goal.category, "露营帐篷")
        self.assertEqual(goal.keyword, "露营帐篷")

        allocation = "预算5000元，想买露营帐篷和投影仪，帮我分配"
        self.assertEqual(self.router.route(allocation).intent, Intent.BUDGET_ALLOCATE)

    def test_leading_usage_scenario_does_not_replace_requested_product(self):
        text = "我在家办公，预算6000元，帮我选一台轻薄本"
        goal = parse_goal(text, self.router.route(text))
        self.assertEqual(goal.category, "轻薄本")
        self.assertEqual(goal.search_query, "轻薄本")
        self.assertEqual(goal.budget_max_cents, 600000)

    def test_computer_category_clarifications_are_recommendations(self):
        self.assertEqual(
            self.router.route("帮我推荐电脑").intent, Intent.PRODUCT_RECOMMEND
        )
        self.assertEqual(
            self.router.route("游戏本，无上限预算，打游戏").intent,
            Intent.PRODUCT_RECOMMEND,
        )
        goal = parse_goal("游戏本就行", self.router.route("游戏本就行"))
        self.assertEqual(goal.category, "游戏本")

    def test_extract_budget_with_unit(self):
        self.assertEqual(extract_budget("预算 1.5 万"), (None, 1500000))
        self.assertEqual(extract_budget("你好，我想买一个1w左右的电脑"), (None, 1000000))
        self.assertEqual(extract_budget("游戏，1w"), (None, 1000000))
        self.assertEqual(extract_budget("预算 8K 的游戏本"), (None, 800000))
        self.assertEqual(extract_search_keyword("你好，我想买一个1w左右的电脑"), "电脑")
        self.assertEqual(extract_budget("我有1w块钱预算，想买台电脑"), (None, 1000000))
        self.assertEqual(extract_search_keyword("我有1w块钱预算，想买台电脑"), "电脑")

    def test_jd_product_url_routes_to_price_compare_and_uses_sku(self):
        text = "https://item.jd.com/100242245494.html"
        route = self.router.route(text)
        goal = parse_goal(text, route)
        self.assertEqual(route.intent, Intent.PRICE_COMPARE)
        self.assertEqual(goal.keyword, "100242245494")
        self.assertEqual(extract_jd_sku("商品编号：100242245494"), "100242245494")

    def test_platform_currency_and_policy_are_structured(self):
        self.assertEqual(extract_platform("去 eBay 查一下"), "ebay")
        self.assertEqual(extract_platform("比较京东和 eBay"), "all")
        self.assertEqual(extract_currency("预算 $100"), "USD")
        goal = parse_goal("去京东查耳机多少钱", self.router.route("去京东查耳机多少钱"))
        self.assertEqual(goal.platform, "jd")
        self.assertEqual(goal.action_type, "read")
        self.assertEqual(
            PolicyRouter().platform_issue(goal, "ebay_browse_api"),
            "requested_platform_unavailable",
        )


if __name__ == "__main__":
    unittest.main()
