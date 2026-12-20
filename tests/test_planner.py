import json
import unittest

from evipick_agent.core.models import (
    Goal,
    Intent,
    Plan,
    PlanStep,
    Ref,
)
from evipick_agent.llm.planner import LLMPlanner
from evipick_agent.core.template_planner import TemplatePlanner, validate_plan
from evipick_agent.tools import build_mock_registry


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.registry = build_mock_registry()

    def test_generated_plan_is_valid(self):
        goal = Goal("推荐机械键盘", Intent.PRODUCT_RECOMMEND, category="机械键盘", keyword="机械键盘")
        plan = TemplatePlanner().create(goal)
        self.assertEqual(validate_plan(plan, self.registry, goal), [])

    def test_hardcoded_sku_is_rejected(self):
        goal = Goal("推荐机械键盘", Intent.PRODUCT_RECOMMEND)
        plan = Plan([PlanStep("prices", "commerce_offer_details", {"sku_ids": ["made-up"]}, [], "价格？")])
        codes = [item.code for item in validate_plan(plan, self.registry, goal)]
        self.assertIn("HARDCODED_SKU_ID", codes)

    def test_monitor_plan_persists_selected_search_result(self):
        goal = Goal(
            "机械键盘降到600元提醒我",
            Intent.PRICE_MONITOR_SET,
            category="机械键盘",
            keyword="机械键盘",
            target_price_cents=60000,
        )
        plan = TemplatePlanner().create(goal)
        self.assertEqual(validate_plan(plan, self.registry, goal), [])
        self.assertEqual(plan.steps[-1].tool, "price_monitor_create")

    def test_monitor_without_target_price_waits_for_clarification(self):
        goal = Goal("机械键盘降价提醒我", Intent.PRICE_MONITOR_SET, category="机械键盘")
        self.assertEqual(TemplatePlanner().create(goal).steps, [])


class FakePlanningProvider:
    provider_name = "fake"
    model = "fake-planner"

    def __init__(self, responses):
        self.responses = list(responses)
        self.messages = []

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.messages.append(messages)
        return self.responses.pop(0)


def plan_response(tool="commerce_search", keyword="机械键盘"):
    return {
        "steps": [
            {
                "step_id": "search",
                "tool": tool,
                "args_json": json.dumps(
                    {
                        "keyword": keyword,
                        "sort_by": "comment_score",
                        "page_size": 20,
                        "price_max": 150000,
                    },
                    ensure_ascii=False,
                ),
                "depends_on": [],
                "sub_question": "有哪些候选商品？",
                "critical": True,
            },
            {
                "step_id": "prices",
                "tool": "commerce_offer_details",
                "args_json": json.dumps(
                    {
                        "sku_ids": {
                            "$ref": {"step_id": "search", "path": "items.*.sku_id"}
                        }
                    }
                ),
                "depends_on": ["search"],
                "sub_question": "实时价格如何？",
                "critical": True,
            },
        ]
    }


class LLMPlannerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = build_mock_registry()
        self.goal = Goal(
            "预算1500元推荐机械键盘",
            Intent.PRODUCT_RECOMMEND,
            category="机械键盘",
            keyword="机械键盘",
            budget_max_cents=150000,
        )
        self.allowed = ["commerce_search", "commerce_offer_details"]

    async def test_llm_generates_valid_dag_and_decodes_refs(self):
        provider = FakePlanningProvider([plan_response()])
        outcome = await LLMPlanner(provider).create(
            self.goal, self.registry, self.allowed
        )
        self.assertEqual(outcome.source, "llm")
        self.assertEqual(outcome.attempts, 1)
        self.assertEqual(outcome.plan.steps[1].args["sku_ids"].step_id, "search")
        self.assertEqual(validate_plan(outcome.plan, self.registry, self.goal), [])

    async def test_llm_can_clarify_before_creating_tool_plan(self):
        provider = FakePlanningProvider([
            {
                "action": "clarify",
                "clarification_question": "这台电脑主要用于游戏、办公还是设计剪辑？",
                "steps": [],
            }
        ])
        outcome = await LLMPlanner(provider).create(
            self.goal, self.registry, self.allowed
        )
        self.assertEqual(outcome.source, "llm")
        self.assertEqual(outcome.action, "clarify")
        self.assertEqual(outcome.plan.steps, [])
        self.assertIn("游戏", outcome.clarification_question)

    async def test_invalid_plan_is_replanned_with_violations(self):
        provider = FakePlanningProvider([plan_response("invented_tool"), plan_response()])
        outcome = await LLMPlanner(provider).create(
            self.goal, self.registry, self.allowed
        )
        self.assertEqual(outcome.source, "llm")
        self.assertEqual(outcome.attempts, 2)
        second_prompt = provider.messages[1][1].content
        self.assertIn("UNKNOWN_TOOL", second_prompt)

    async def test_invalid_plans_fall_back_after_two_replans(self):
        provider = FakePlanningProvider([plan_response("invented_tool")] * 3)
        outcome = await LLMPlanner(provider).create(
            self.goal, self.registry, self.allowed
        )
        self.assertEqual(outcome.source, "template_fallback")
        self.assertEqual(outcome.attempts, 3)
        self.assertEqual(outcome.fallback_reason, "validation_failed")
        self.assertEqual(validate_plan(outcome.plan, self.registry, self.goal), [])

    async def test_result_replan_must_make_progress_when_execution_succeeded(self):
        provider = FakePlanningProvider(
            [plan_response(), plan_response(keyword="静音机械键盘")]
        )
        previous = [
            {
                "step_id": "search",
                "tool": "commerce_search",
                "args": {
                    "keyword": "机械键盘",
                    "sort_by": "comment_score",
                    "page_size": 20,
                    "price_max": 150000,
                },
            },
            {
                "step_id": "prices",
                "tool": "commerce_offer_details",
                "args": {
                    "sku_ids": {
                        "$ref": {"step_id": "search", "path": "items.*.sku_id"}
                    }
                },
            },
        ]
        outcome = await LLMPlanner(provider).create(
            self.goal,
            self.registry,
            self.allowed,
            execution_feedback={
                "previous_plan": previous,
                "execution_errors": {},
                "review": {"decision": "replan"},
            },
        )
        self.assertEqual(outcome.source, "llm")
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(outcome.plan.steps[0].args["keyword"], "静音机械键盘")
        self.assertIn("NO_PROGRESS_REPLAN", provider.messages[1][1].content)

    async def test_zhihu_extract_must_reference_search_items(self):
        from evipick_agent.tools import register_zhihu_tools

        class FakeZhihu:
            async def search_feeds(
                self, keyword, max_notes=12, _idempotency_key=""
            ):
                return {"items": []}

        register_zhihu_tools(self.registry, FakeZhihu())
        goal = Goal(
            "预算10000元，请去知乎搜索游戏本",
            Intent.PRODUCT_RECOMMEND,
            category="电脑",
            keyword="游戏本",
            budget_max_cents=1000000,
        )
        invalid = {
            "action": "execute",
            "clarification_question": None,
            "steps": [
                {
                    "step_id": "zhihu_search",
                    "tool": "zhihu_search_feeds",
                    "args_json": json.dumps({"keyword": "万元游戏本", "max_notes": 12}),
                    "depends_on": [],
                    "sub_question": "搜索公开问答",
                    "critical": True,
                },
                {
                    "step_id": "zhihu_models",
                    "tool": "zhihu_model_extract",
                    "args_json": json.dumps(
                        {
                            "notes": {
                                "$ref": {
                                    "step_id": "zhihu_search",
                                    "path": "feeds",
                                }
                            },
                            "top_k": 10,
                        }
                    ),
                    "depends_on": ["zhihu_search"],
                    "sub_question": "提取型号",
                    "critical": True,
                },
            ],
        }
        valid = dict(invalid)
        valid["steps"] = [dict(item) for item in invalid["steps"]]
        valid["steps"][1]["args_json"] = json.dumps(
            {
                "notes": {
                    "$ref": {"step_id": "zhihu_search", "path": "items"}
                },
                "top_k": 10,
            }
        )
        provider = FakePlanningProvider([invalid, valid])

        outcome = await LLMPlanner(provider).create(
            goal,
            self.registry,
            ["zhihu_search_feeds", "zhihu_model_extract"],
            zhihu_consent=True,
        )

        self.assertEqual(outcome.source, "llm")
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(outcome.plan.steps[1].args["notes"], Ref("zhihu_search", "items"))
        self.assertIn("INVALID_ZHIHU_NOTES_SOURCE", provider.messages[1][1].content)


if __name__ == "__main__":
    unittest.main()
