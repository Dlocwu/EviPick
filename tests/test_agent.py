import unittest
import json
from datetime import date

from evipick_agent.agent import EviPickAgent
from evipick_agent.evidence import EvidenceStore
from evipick_agent.models import Answer, Intent, TimingScore
from evipick_agent.llm import OpenAIProvider
from evipick_agent.llm.models import LLMProviderError
from evipick_agent.registry import ToolRegistry, ToolSpec
from evipick_agent.tools import build_mock_registry
from evipick_agent.verifier import Verifier


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_unimplemented_budget_allocation_does_not_run_misleading_search(self):
        result = await EviPickAgent(build_mock_registry()).run(
            "预算5000元，帮我在扫地机器人和咖啡机之间分配"
        )
        self.assertEqual(result.intent, Intent.BUDGET_ALLOCATE)
        self.assertEqual(result.trace["tools"], [])
        self.assertIn("跨品类预算分配", result.answer)

    async def test_critical_tool_error_is_reviewed_and_replanned(self):
        calls = {"search": 0, "prices": 0}

        async def search(keyword, price_max=None, _idempotency_key="", **kwargs):
            del keyword, price_max, _idempotency_key, kwargs
            calls["search"] += 1
            return {
                "items": [
                    {
                        "sku_id": "ok-1",
                        "title": "恢复后的降噪蓝牙耳机",
                        "category": "蓝牙耳机",
                        "current_price_cents": 89900,
                        "features": ["无线", "降噪"],
                        "stock_available": True,
                        "deliveryable": True,
                        "comment_score": 4.8,
                    }
                ],
                "candidate_count": 1,
                "source": "test",
            }

        async def prices(sku_ids, _idempotency_key=""):
            del _idempotency_key
            calls["prices"] += 1
            # 第一轮耗尽执行器的三次尝试；第二轮应复用搜索结果，
            # 只重新执行这个失败的后代步骤。
            if calls["prices"] <= 3:
                raise RuntimeError("temporary price failure")
            return {
                "prices": {
                    sku_id: {
                        "current_price_cents": 89900,
                        "original_price_cents": 99900,
                        "lowest_price_cents": 87900,
                    }
                    for sku_id in sku_ids
                }
            }

        registry = ToolRegistry()
        registry.register(ToolSpec("jd_search", "搜索商品", search, ["keyword"]))
        registry.register(ToolSpec("jd_price_info", "查询价格", prices, ["sku_ids"]))

        class RecoveryProvider:
            provider_name = "deepseek"
            model = "test-error-recovery"

            def __init__(self):
                self.calls = 0

            @staticmethod
            def plan(keyword):
                return {
                    "action": "execute",
                    "clarification_question": None,
                    "steps": [
                        {
                            "step_id": "search",
                            "tool": "jd_search",
                            "args_json": json.dumps(
                                {"keyword": keyword, "price_max": 100000},
                                ensure_ascii=False,
                            ),
                            "depends_on": [],
                            "sub_question": "搜索满足需求的候选",
                            "critical": True,
                        },
                        {
                            "step_id": "prices",
                            "tool": "jd_price_info",
                            "args_json": json.dumps(
                                {
                                    "sku_ids": {
                                        "$ref": {
                                            "step_id": "search",
                                            "path": "items.*.sku_id",
                                        }
                                    }
                                }
                            ),
                            "depends_on": ["search"],
                            "sub_question": "核验实时价格",
                            "critical": True,
                        },
                    ],
                }

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.calls += 1
                if "verification_decision" in schema.get("properties", {}):
                    return {
                        "verification_decision": "accept",
                        "reason": "最终回复与已恢复的工具证据一致。",
                        "issues": [],
                        "revised_answer": None,
                    }
                if "answer" in schema.get("properties", {}):
                    return {
                        "answer": "工具恢复后，已找到恢复后的降噪蓝牙耳机候选。",
                        "timing_conclusion": None,
                    }
                if self.calls == 1:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "蓝牙耳机",
                        "keyword": "降噪蓝牙耳机",
                        "budget_min_cents": None,
                        "budget_max_cents": 100000,
                        "features": ["无线", "降噪"],
                    }
                if self.calls == 2:
                    return self.plan("降噪 蓝牙耳机")
                if self.calls == 3:
                    # 由于关键步骤失败，运行时安全机制必须拒绝此次接受决定。
                    return {
                        "decision": "accept",
                        "reason": "错误地接受失败结果",
                        "missing_requirements": [],
                        "replan_instruction": None,
                        "clarification_question": None,
                    }
                if self.calls == 4:
                    return self.plan("降噪 蓝牙耳机")
                return {
                    "decision": "accept",
                    "reason": "候选和价格均已恢复。",
                    "missing_requirements": [],
                    "replan_instruction": None,
                    "clarification_question": None,
                }

        provider = RecoveryProvider()
        result = await EviPickAgent(registry, llm_provider=provider).run(
            "预算1000元，推荐降噪蓝牙耳机"
        )
        self.assertTrue(result.verified, result.issues)
        self.assertEqual(provider.calls, 7)
        first_round = result.trace["agent_loop"][0]
        self.assertEqual(first_round["review"]["decision"], "replan")
        self.assertTrue(first_round["execution"]["partial"])
        self.assertTrue(first_round["execution"]["errors"]["prices"]["critical"])
        self.assertEqual(first_round["replan_status"], "executed")
        second_round = result.trace["agent_loop"][1]
        self.assertEqual(second_round["review"]["decision"], "accept")
        self.assertEqual(second_round["execution"]["reused_steps"], ["search"])
        self.assertEqual(second_round["execution"]["executed_steps"], ["prices"])
        self.assertEqual(calls, {"search": 1, "prices": 4})
        self.assertIn("恢复后的降噪蓝牙耳机", result.answer)

    async def test_login_required_stops_loop_without_reviewer_or_replan(self):
        class LoginRequiredError(RuntimeError):
            code = "JD_LOGIN_REQUIRED"
            retryable = False

        async def search(keyword, _idempotency_key="", **kwargs):
            del keyword, _idempotency_key, kwargs
            raise LoginRequiredError("JD_LOGIN_REQUIRED")

        async def prices(sku_ids, _idempotency_key=""):
            del sku_ids, _idempotency_key
            return {"prices": {}}

        registry = ToolRegistry()
        registry.register(ToolSpec("jd_search", "搜索商品", search, ["keyword"]))
        registry.register(ToolSpec("jd_price_info", "查询价格", prices, ["sku_ids"]))

        class Provider:
            provider_name = "deepseek"
            model = "test-login-stop"

            def __init__(self):
                self.calls = 0

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "电脑",
                        "keyword": "游戏电脑",
                        "budget_min_cents": None,
                        "budget_max_cents": 1000000,
                        "features": ["游戏"],
                    }
                if self.calls == 2:
                    return {
                        "action": "execute",
                        "clarification_question": None,
                        "steps": [
                            {
                                "step_id": "search",
                                "tool": "jd_search",
                                "args_json": '{"keyword":"游戏电脑","price_max":1000000}',
                                "depends_on": [],
                                "sub_question": "搜索候选",
                                "critical": True,
                            },
                            {
                                "step_id": "prices",
                                "tool": "jd_price_info",
                                "args_json": '{"sku_ids":{"$ref":{"step_id":"search","path":"items.*.sku_id"}}}',
                                "depends_on": ["search"],
                                "sub_question": "读取价格",
                                "critical": True,
                            },
                        ],
                    }
                raise AssertionError("reviewer must not run for JD_LOGIN_REQUIRED")

        provider = Provider()
        result = await EviPickAgent(
            registry,
            llm_provider=provider,
            data_source="jd_browser_playwright",
        ).run("预算1万元，推荐游戏电脑", {"jd_access_consent": True})

        self.assertEqual(provider.calls, 2)
        self.assertFalse(result.verified)
        self.assertIn("python3 -m evipick_agent.jd_login", result.answer)
        self.assertEqual(result.trace["agent_loop"][0]["status"], "review_skipped")
        self.assertEqual(
            result.trace["agent_loop"][0]["error_codes"], ["JD_LOGIN_REQUIRED"]
        )

    async def test_llm_planner_asks_before_searching_broad_computer_goal(self):
        class ClarifyingProvider:
            provider_name = "deepseek"
            model = "test-clarifier"

            def __init__(self):
                self.calls = 0

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.98,
                        "category": "我有1w块钱预算",
                        "keyword": "我有1w块钱预算",
                        "budget_min_cents": None,
                        "budget_max_cents": None,
                        "features": [],
                    }
                return {
                    "action": "clarify",
                    "clarification_question": "电脑主要用于游戏、办公、设计剪辑还是便携使用？",
                    "steps": [],
                }

        result = await EviPickAgent(
            build_mock_registry(),
            llm_provider=ClarifyingProvider(),
            data_source="jd_browser_playwright",
        ).run("我要1w块钱预算买电脑，京东")
        self.assertEqual(result.trace["route"], "agent_loop")
        self.assertEqual(result.trace["planner"]["action"], "clarify")
        self.assertEqual(result.trace["tools"], [])
        self.assertEqual(result.trace["goal"]["category"], "电脑")
        self.assertEqual(result.trace["goal"]["budget_max_cents"], 1000000)
        self.assertIn("游戏", result.answer)
        self.assertNotIn("是否允许我打开京东", result.answer)

    async def test_llm_goal_semantically_clarifies_incompatible_product_variants(self):
        class RequirementProvider:
            provider_name = "deepseek"
            model = "test-requirement-gate"

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                properties = schema.get("properties", {})
                if "intent" in properties:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "充电器",
                        "keyword": "charger",
                        "budget_min_cents": None,
                        "budget_max_cents": None,
                        "features": [],
                        "platform": None,
                        "search_query": "charger",
                        "currency": None,
                        "requirement_decision": "clarify",
                        "missing_dimension": "适配设备",
                        "clarification_question": "这个充电器主要给什么设备使用？如果知道型号可以直接告诉我。",
                        "decision_reason": "不同设备需要的接口和功率可能不兼容。",
                    }
                if "verification_decision" in properties:
                    return {
                        "verification_decision": "accept",
                        "reason": "只询问一个兼容性关键问题。",
                        "issues": [],
                        "revised_answer": None,
                    }
                raise AssertionError("需求澄清后不应调用 Planner 或回答生成器")

        result = await EviPickAgent(
            build_mock_registry(), llm_provider=RequirementProvider()
        ).run("预算不限，我想买充电器")

        self.assertEqual(result.trace["planner"]["source"], "llm_goal")
        self.assertEqual(result.trace["planner"]["action"], "clarify")
        self.assertEqual(result.trace["llm"]["missing_dimension"], "适配设备")
        self.assertEqual(result.trace["tools"], [])
        self.assertIn("什么设备", result.answer)

    async def test_llm_mode_does_not_force_budget_clarification(self):
        class ExploratoryProvider:
            provider_name = "deepseek"
            model = "test-exploratory-search"

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                properties = schema.get("properties", {})
                if "intent" in properties:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "抽纸",
                        "keyword": "抽纸",
                        "budget_min_cents": None,
                        "budget_max_cents": None,
                        "features": [],
                        "platform": None,
                        "search_query": "抽纸",
                        "currency": None,
                        "requirement_decision": "execute",
                        "missing_dimension": None,
                        "clarification_question": None,
                        "decision_reason": "缺少预算只影响排序，不妨碍探索性搜索。",
                    }
                if "steps" in properties:
                    return {
                        "action": "clarify",
                        "clarification_question": "你更在意柔软度、层数还是整箱单价？",
                        "steps": [],
                    }
                if "verification_decision" in properties:
                    return {
                        "verification_decision": "accept",
                        "reason": "没有把预算作为强制条件。",
                        "issues": [],
                        "revised_answer": None,
                    }
                raise AssertionError("unexpected schema")

        result = await EviPickAgent(
            build_mock_registry(), llm_provider=ExploratoryProvider()
        ).run("我想看看抽纸")

        self.assertEqual(result.trace["llm"]["requirement_decision"], "execute")
        self.assertEqual(result.trace["planner"]["source"], "llm")
        self.assertNotIn("预算大概是多少", result.answer)

    async def test_llm_drives_plan_generation(self):
        class SequencedProvider:
            provider_name = "deepseek"
            model = "test-planner"

            def __init__(self):
                self.calls = 0

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.calls += 1
                if "verification_decision" in schema.get("properties", {}):
                    return {
                        "verification_decision": "accept",
                        "reason": "最终回复与证据一致。",
                        "issues": [],
                        "revised_answer": None,
                    }
                if "answer" in schema.get("properties", {}):
                    return {
                        "answer": "我已根据证据整理出符合预算的机械键盘候选。",
                        "timing_conclusion": None,
                    }
                if self.calls == 1:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.98,
                        "category": "机械键盘",
                        "keyword": "机械键盘",
                        "budget_min_cents": None,
                        "budget_max_cents": 150000,
                        "features": ["静音", "办公"],
                    }
                if self.calls == 3:
                    return {
                        "decision": "accept",
                        "reason": "候选商品符合品类、预算和关键特征。",
                        "missing_requirements": [],
                        "replan_instruction": None,
                        "clarification_question": None,
                    }
                return {
                    "steps": [
                        {
                            "step_id": "search",
                            "tool": "jd_search",
                            "args_json": json.dumps({
                                "keyword": "机械键盘",
                                "price_max": 150000,
                                "sort_by": "comment_score",
                                "page_size": 20,
                            }, ensure_ascii=False),
                            "depends_on": [],
                            "sub_question": "哪些机械键盘满足需求？",
                            "critical": True,
                        },
                        {
                            "step_id": "prices",
                            "tool": "jd_price_info",
                            "args_json": json.dumps({
                                "sku_ids": {"$ref": {"step_id": "search", "path": "items.*.sku_id"}}
                            }),
                            "depends_on": ["search"],
                            "sub_question": "它们的实时价格与历史位置如何？",
                            "critical": True,
                        },
                    ]
                }

        provider = SequencedProvider()
        result = await EviPickAgent(
            build_mock_registry(today=date(2026, 9, 14)), llm_provider=provider
        ).run("预算1500，推荐夜间办公用的机械键盘")
        self.assertTrue(result.verified, result.issues)
        self.assertEqual(result.trace["planner"]["source"], "llm")
        self.assertEqual(result.trace["planner"]["attempts"], 1)
        self.assertEqual(provider.calls, 5)
        self.assertEqual(result.trace["llm"]["answer_source"], "llm")
        self.assertEqual(
            [step["tool"] for step in result.trace["plan"]],
            ["commerce_search", "commerce_offer_details"],
        )
        self.assertEqual(result.trace["agent_loop"][0]["review"]["decision"], "accept")

    async def test_untraceable_llm_answer_falls_back_to_safe_reporter(self):
        class UnsafeAnswerProvider:
            provider_name = "deepseek"
            model = "unsafe-answer-test"

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                properties = schema.get("properties", {})
                if "verification_decision" in properties:
                    return {
                        "verification_decision": "rewrite",
                        "reason": "草稿包含无证据价格和绝对化结论。",
                        "issues": ["无证据价格", "绝对化结论"],
                        "revised_answer": "当前证据仅支持展示已查询到的机械键盘候选。",
                    }
                if "intent" in properties:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "机械键盘",
                        "keyword": "机械键盘",
                        "budget_min_cents": None,
                        "budget_max_cents": 150000,
                        "features": ["静音"],
                    }
                if "steps" in properties:
                    return {
                        "action": "execute",
                        "clarification_question": None,
                        "steps": [
                            {
                                "step_id": "search",
                                "tool": "jd_search",
                                "args_json": '{"keyword":"机械键盘","price_max":150000}',
                                "depends_on": [],
                                "sub_question": "查询候选",
                                "critical": True,
                            },
                            {
                                "step_id": "prices",
                                "tool": "jd_price_info",
                                "args_json": '{"sku_ids":{"$ref":{"step_id":"search","path":"items.*.sku_id"}}}',
                                "depends_on": ["search"],
                                "sub_question": "核验价格",
                                "critical": True,
                            },
                        ],
                    }
                if "decision" in properties:
                    return {
                        "decision": "accept",
                        "reason": "证据满足需求",
                        "missing_requirements": [],
                        "replan_instruction": None,
                        "clarification_question": None,
                    }
                return {
                    "answer": "这款只要 ¥1.00，一定要买。",
                    "timing_conclusion": None,
                }

        result = await EviPickAgent(
            build_mock_registry(today=date(2026, 9, 14)),
            llm_provider=UnsafeAnswerProvider(),
        ).run("预算1500，推荐静音机械键盘")

        self.assertTrue(result.verified, result.issues)
        self.assertNotIn("¥1.00", result.answer)
        self.assertNotIn("一定要买", result.answer)
        self.assertEqual(
            result.trace["llm"]["answer_source"],
            "llm_verifier_rewrite",
        )

    async def test_unexpected_planner_error_falls_back_to_safe_template(self):
        class BrokenPlannerProvider:
            provider_name = "deepseek"
            model = "broken-planner-test"

            def __init__(self):
                self.calls = 0

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.calls += 1
                if "verification_decision" in schema.get("properties", {}):
                    return {
                        "verification_decision": "accept",
                        "reason": "规则模板生成的证据化回复可以回答用户。",
                        "issues": [],
                        "revised_answer": None,
                    }
                if "intent" in schema.get("properties", {}):
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "机械键盘",
                        "keyword": "机械键盘",
                        "budget_min_cents": None,
                        "budget_max_cents": 150000,
                        "features": ["静音"],
                    }
                raise RuntimeError("unexpected planner failure")

        result = await EviPickAgent(
            build_mock_registry(today=date(2026, 9, 14)),
            llm_provider=BrokenPlannerProvider(),
        ).run("预算1500，推荐静音机械键盘")

        self.assertTrue(result.verified, result.issues)
        self.assertEqual(result.trace["planner"]["source"], "template_fallback")
        self.assertIn("unexpected planner failure", result.trace["llm"]["planner_error"])
        self.assertIn("洛斐", result.answer)

    async def test_llm_reviews_results_and_replans_once(self):
        class LoopProvider:
            provider_name = "deepseek"
            model = "test-agent-loop"

            def __init__(self):
                self.calls = 0

            @staticmethod
            def plan(keyword):
                return {
                    "steps": [
                        {
                            "step_id": "search",
                            "tool": "jd_search",
                            "args_json": json.dumps({
                                "keyword": keyword,
                                "price_max": 150000,
                                "sort_by": "comment_score",
                                "page_size": 20,
                            }, ensure_ascii=False),
                            "depends_on": [],
                            "sub_question": "哪些商品满足需求？",
                            "critical": True,
                        },
                        {
                            "step_id": "prices",
                            "tool": "jd_price_info",
                            "args_json": json.dumps({
                                "sku_ids": {"$ref": {"step_id": "search", "path": "items.*.sku_id"}}
                            }),
                            "depends_on": ["search"],
                            "sub_question": "价格是否可验证？",
                            "critical": True,
                        },
                    ]
                }

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                self.calls += 1
                if "verification_decision" in schema.get("properties", {}):
                    return {
                        "verification_decision": "accept",
                        "reason": "最终回复符合重规划后的证据。",
                        "issues": [],
                        "revised_answer": None,
                    }
                if "answer" in schema.get("properties", {}):
                    return {
                        "answer": "调整搜索策略后，候选已覆盖静音和无线需求。",
                        "timing_conclusion": None,
                    }
                if self.calls == 1:
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.98,
                        "category": "机械键盘",
                        "keyword": "机械键盘",
                        "budget_min_cents": None,
                        "budget_max_cents": 150000,
                        "features": ["静音", "无线"],
                    }
                if self.calls == 2:
                    return self.plan("机械键盘")
                if self.calls == 3:
                    return {
                        "decision": "replan",
                        "reason": "首轮搜索词没有突出静音和无线。",
                        "missing_requirements": ["静音", "无线"],
                        "replan_instruction": "将静音、无线约束加入搜索词。",
                        "clarification_question": None,
                    }
                if self.calls == 4:
                    return self.plan("静音 无线 机械键盘")
                return {
                    "decision": "accept",
                    "reason": "新候选已覆盖用户的关键特征。",
                    "missing_requirements": [],
                    "replan_instruction": None,
                    "clarification_question": None,
                }

        provider = LoopProvider()
        result = await EviPickAgent(
            build_mock_registry(today=date(2026, 9, 14)), llm_provider=provider
        ).run("预算1500，推荐静音无线机械键盘")
        self.assertTrue(result.verified, result.issues)
        self.assertEqual(provider.calls, 7)
        self.assertEqual(result.trace["agent_loop"][0]["review"]["decision"], "replan")
        self.assertEqual(result.trace["agent_loop"][0]["replan_status"], "executed")
        self.assertEqual(result.trace["agent_loop"][1]["review"]["decision"], "accept")

    async def test_agent_loop_supports_two_execution_replans(self):
        class MultiReplanProvider:
            provider_name = "deepseek"
            model = "test-multi-replan"

            def __init__(self):
                self.calls = 0

            @staticmethod
            def plan(page_size):
                return {
                    "action": "execute",
                    "clarification_question": None,
                    "steps": [
                        {
                            "step_id": "search",
                            "tool": "jd_search",
                            "args_json": json.dumps({
                                "keyword": "静音无线机械键盘",
                                "price_max": 150000,
                                "sort_by": "comment_score",
                                "page_size": page_size,
                            }, ensure_ascii=False),
                            "depends_on": [],
                            "sub_question": "搜索候选",
                            "critical": True,
                        },
                        {
                            "step_id": "prices",
                            "tool": "jd_price_info",
                            "args_json": json.dumps({
                                "sku_ids": {"$ref": {"step_id": "search", "path": "items.*.sku_id"}}
                            }),
                            "depends_on": ["search"],
                            "sub_question": "核验价格",
                            "critical": True,
                        },
                    ],
                }

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                del messages, max_tokens, temperature
                self.calls += 1
                if "answer" in schema.get("properties", {}):
                    return {"answer": "两次局部调整后，已找到静音无线机械键盘。", "timing_conclusion": None}
                if "intent" in schema.get("properties", {}):
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "机械键盘",
                        "keyword": "静音无线机械键盘",
                        "budget_min_cents": None,
                        "budget_max_cents": 150000,
                        "features": ["静音", "无线"],
                    }
                if "steps" in schema.get("properties", {}):
                    plan_number = sum(
                        1 for call in range(1, self.calls + 1) if call in {2, 4, 6}
                    )
                    return self.plan({1: 20, 2: 10, 3: 5}.get(plan_number, 5))
                if self.calls in {3, 5}:
                    return {
                        "decision": "replan",
                        "reason": "继续缩小候选集合。",
                        "missing_requirements": ["候选精度"],
                        "replan_instruction": "缩小候选集合后重试。",
                        "clarification_question": None,
                    }
                return {
                    "decision": "accept",
                    "reason": "证据已经足够。",
                    "missing_requirements": [],
                    "replan_instruction": None,
                    "clarification_question": None,
                }

        result = await EviPickAgent(
            build_mock_registry(today=date(2026, 9, 14)),
            llm_provider=MultiReplanProvider(),
        ).run("预算1500，推荐静音无线机械键盘")

        self.assertEqual(len(result.trace["agent_loop"]), 3)
        self.assertEqual(
            [item["review"]["decision"] for item in result.trace["agent_loop"]],
            ["replan", "replan", "accept"],
        )
        self.assertEqual(result.trace["agent_loop_budget"]["max_replans"], 2)
        self.assertEqual(result.trace["agent_loop_budget"]["tool_calls_used"], 6)

    async def test_identical_successful_replan_stops_without_rerunning_tools(self):
        class NoProgressProvider:
            provider_name = "deepseek"
            model = "test-no-progress"

            def __init__(self):
                self.plan_calls = 0

            @staticmethod
            def plan():
                return {
                    "action": "execute",
                    "clarification_question": None,
                    "steps": [
                        {
                            "step_id": "search",
                            "tool": "jd_search",
                            "args_json": json.dumps({
                                "keyword": "静音无线机械键盘",
                                "price_max": 150000,
                                "sort_by": "comment_score",
                                "page_size": 20,
                            }, ensure_ascii=False),
                            "depends_on": [],
                            "sub_question": "搜索候选",
                            "critical": True,
                        },
                        {
                            "step_id": "prices",
                            "tool": "jd_price_info",
                            "args_json": json.dumps({
                                "sku_ids": {"$ref": {"step_id": "search", "path": "items.*.sku_id"}}
                            }),
                            "depends_on": ["search"],
                            "sub_question": "核验价格",
                            "critical": True,
                        },
                    ],
                }

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                del messages, max_tokens, temperature
                if "answer" in schema.get("properties", {}):
                    return {"answer": "已有候选可以回答。", "timing_conclusion": None}
                if "intent" in schema.get("properties", {}):
                    return {
                        "intent": "product_recommend",
                        "confidence": 0.99,
                        "category": "机械键盘",
                        "keyword": "静音无线机械键盘",
                        "budget_min_cents": None,
                        "budget_max_cents": 150000,
                        "features": ["静音", "无线"],
                    }
                if "steps" in schema.get("properties", {}):
                    self.plan_calls += 1
                    return self.plan()
                return {
                    "decision": "replan",
                    "reason": "尝试重复同一计划。",
                    "missing_requirements": [],
                    "replan_instruction": "重复搜索。",
                    "clarification_question": None,
                }

        provider = NoProgressProvider()
        result = await EviPickAgent(
            build_mock_registry(today=date(2026, 9, 14)), llm_provider=provider
        ).run("预算1500，推荐静音无线机械键盘")

        # Planner 给模型两次有边界的修正机会，但运行时绝不会再次执行未改变的计划。
        self.assertEqual(provider.plan_calls, 4)
        self.assertEqual(len(result.trace["agent_loop"]), 1)
        self.assertEqual(result.trace["agent_loop"][0]["replan_status"], "no_progress")
        self.assertEqual(result.trace["agent_loop_budget"]["tool_calls_used"], 2)

    async def test_recommendation_is_verified(self):
        agent = EviPickAgent(build_mock_registry(today=date(2026, 9, 14)))
        result = await agent.run("我在家办公，老婆睡眠浅，预算1500，推荐颜值好的机械键盘")
        self.assertEqual(result.intent, Intent.PRODUCT_RECOMMEND)
        self.assertTrue(result.verified, result.issues)
        self.assertIn("洛斐", result.answer)
        self.assertIn("¥569.00", result.answer)

    async def test_timing_uses_rule_engine_conclusion(self):
        agent = EviPickAgent(build_mock_registry(today=date(2026, 10, 20)))
        result = await agent.run("iPhone 16 现在买还是等双十一？")
        self.assertTrue(result.verified, result.issues)
        self.assertIn("强烈建议等待", result.answer)
        self.assertEqual(result.trace["evidence"]["timing_score"], "strongly_wait")

    async def test_price_compare(self):
        agent = EviPickAgent(build_mock_registry(today=date(2026, 9, 14)))
        result = await agent.run("iPhone 16 现在什么价，贵不贵？")
        self.assertTrue(result.verified, result.issues)
        self.assertIn("¥6599.00", result.answer)

    async def test_llm_enriches_goal_without_bypassing_verifier(self):
        def transport(url, headers, payload, timeout):
            if "verification_decision" in json.dumps(payload, ensure_ascii=False):
                output_text = (
                    '{"verification_decision":"accept","reason":"回复与证据一致",'
                    '"issues":[],"revised_answer":null}'
                )
            else:
                output_text = (
                    '{"category":"机械键盘","keyword":"机械键盘",'
                    '"budget_min_cents":null,"budget_max_cents":150000,'
                    '"features":["静音","办公"]}'
                )
            return {
                "id": "resp_goal",
                "model": "test-model",
                "status": "completed",
                "output_text": output_text,
                "usage": {},
            }

        provider = OpenAIProvider(
            "secret", "test-model", "https://api.openai.test/v1", transport=transport
        )
        agent = EviPickAgent(
            build_mock_registry(today=date(2026, 9, 14)), llm_provider=provider
        )
        result = await agent.run("预算1500，推荐夜间办公用的机械键盘")
        self.assertTrue(result.verified, result.issues)
        self.assertTrue(result.trace["llm"]["goal_enriched"])
        self.assertEqual(result.trace["llm"]["provider"], "openai")
        self.assertIn("洛斐", result.answer)

    async def test_llm_routes_open_ended_shopping_request(self):
        def transport(url, headers, payload, timeout):
            return {
                "id": "resp_intent",
                "model": "test-model",
                "status": "completed",
                "output_text": (
                    '{"intent":"product_recommend","confidence":0.94,'
                    '"category":"笔记本电脑","keyword":"剪视频 笔记本电脑",'
                    '"budget_min_cents":null,"budget_max_cents":null,'
                    '"features":["视频剪辑"]}'
                ),
                "usage": {},
            }

        provider = OpenAIProvider(
            "secret", "test-model", "https://api.openai.test/v1", transport=transport
        )
        agent = EviPickAgent(build_mock_registry(), llm_provider=provider)
        result = await agent.run("预算8000，给我挑一台适合剪视频的设备")
        self.assertEqual(result.intent, Intent.PRODUCT_RECOMMEND)
        self.assertEqual(result.trace["route"], "agent_loop")
        self.assertEqual(result.trace["llm"]["proposed_intent"], "product_recommend")
        self.assertFalse(result.trace["llm"]["intent_applied"])
        self.assertEqual(result.trace["goal"]["category"], "笔记本电脑")
        self.assertIn("commerce_search", result.trace["tools"])

    async def test_low_confidence_llm_intent_keeps_safe_fallback(self):
        def transport(url, headers, payload, timeout):
            return {
                "id": "resp_low_confidence",
                "model": "test-model",
                "status": "completed",
                "output_text": (
                    '{"intent":"product_recommend","confidence":0.4,'
                    '"category":null,"keyword":null,"budget_min_cents":null,'
                    '"budget_max_cents":null,"features":[]}'
                ),
                "usage": {},
            }

        provider = OpenAIProvider(
            "secret", "test-model", "https://api.openai.test/v1", transport=transport
        )
        result = await EviPickAgent(build_mock_registry(), llm_provider=provider).run("随便看看")
        self.assertEqual(result.intent, Intent.OPEN_ENDED)
        self.assertFalse(result.trace["llm"]["intent_applied"])
        self.assertEqual(result.trace["tools"], [])

    async def test_greeting_uses_llm_conversation_responder_without_tool_plan(self):
        calls = {"count": 0, "instructions": []}

        def transport(url, headers, payload, timeout):
            calls["count"] += 1
            calls["instructions"].append(payload.get("instructions", ""))
            if calls["count"] == 2:
                return {
                    "id": "resp_greeting_reply",
                    "model": "test-model",
                    "status": "completed",
                    "output_text": '{"reply":"你好！我是 EviPick，可以帮你一起梳理购物需求。"}',
                    "usage": {},
                }
            return {
                "id": "resp_greeting",
                "model": "test-model",
                "status": "completed",
                "output_text": (
                    '{"intent":"open_ended","confidence":0.99,'
                    '"category":null,"keyword":"你好",'
                    '"budget_min_cents":null,"budget_max_cents":null,'
                    '"features":[]}'
                ),
                "usage": {},
            }

        provider = OpenAIProvider(
            "secret", "test-model", "https://api.openai.test/v1", transport=transport
        )
        result = await EviPickAgent(build_mock_registry(), llm_provider=provider).run("你好")
        self.assertEqual(result.intent, Intent.OPEN_ENDED)
        self.assertEqual(result.trace["tools"], [])
        self.assertEqual(result.trace["route"], "conversation")
        self.assertEqual(result.trace["planner"]["source"], "not_required")
        self.assertTrue(result.trace["execution"]["skipped"])
        self.assertEqual(result.trace["llm"]["conversation_response"], "llm")
        self.assertEqual(result.trace["goal"]["keyword"], None)
        self.assertIn("我是 EviPick", result.answer)
        self.assertNotIn("你想买你好", result.answer)
        self.assertTrue(
            any("项目级 Agent 行为契约" in text for text in calls["instructions"])
        )
        self.assertTrue(any("普通对话" in text for text in calls["instructions"]))

    async def test_greeting_rule_fallback_never_treats_greeting_as_product(self):
        result = await EviPickAgent(build_mock_registry()).run("你好")
        self.assertEqual(result.intent, Intent.OPEN_ENDED)
        self.assertEqual(result.trace["tools"], [])
        self.assertIn("LLM 暂时无法生成", result.answer)
        self.assertNotIn("你想买你好", result.answer)

    async def test_llm_can_correct_rule_product_route_to_open_conversation(self):
        class CorrectingProvider:
            provider_name = "deepseek"
            model = "intent-correction-test"

            async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
                if "intent" in schema.get("properties", {}):
                    return {
                        "intent": "open_ended",
                        "confidence": 0.99,
                        "category": None,
                        "keyword": None,
                        "budget_min_cents": None,
                        "budget_max_cents": None,
                        "features": [],
                    }
                return {"reply": "这是一个普通问题，不需要启动商品搜索。"}

        result = await EviPickAgent(
            build_mock_registry(), llm_provider=CorrectingProvider()
        ).run("电脑是什么意思")

        self.assertEqual(result.intent, Intent.OPEN_ENDED)
        self.assertEqual(result.trace["tools"], [])
        self.assertTrue(result.trace["llm"]["intent_applied"])
        self.assertEqual(result.answer, "这是一个普通问题，不需要启动商品搜索。")

    async def test_broad_computer_request_asks_for_subtype_before_search(self):
        result = await EviPickAgent(build_mock_registry()).run("你好，我想买电脑")
        self.assertEqual(result.intent, Intent.OPEN_ENDED)
        self.assertIn("预算大概是多少", result.answer)
        self.assertNotIn("系列、型号、规格或容量", result.answer)
        self.assertEqual(result.trace["tools"], [])

    async def test_colloquial_w_budget_is_not_asked_twice(self):
        result = await EviPickAgent(build_mock_registry()).run("你好，我想买一个1w左右的电脑")
        self.assertEqual(result.trace["goal"]["budget_max_cents"], 1000000)
        self.assertNotIn("预算大概是多少", result.answer)
        self.assertIn("主要是办公、游戏、设计剪辑还是便携使用", result.answer)

    async def test_clarification_does_not_repeat_an_existing_budget(self):
        result = await EviPickAgent(build_mock_registry()).run("预算2000元，我想买茅台")
        self.assertEqual(result.intent, Intent.OPEN_ENDED)
        self.assertNotIn("预算大概是多少", result.answer)
        self.assertIn("最在意什么规格或使用场景", result.answer)
        self.assertEqual(result.trace["tools"], [])

    async def test_llm_failure_trace_contains_safe_diagnostic(self):
        def transport(url, headers, payload, timeout):
            raise LLMProviderError(
                "openai", "insufficient balance", status_code=402, retryable=False
            )

        provider = OpenAIProvider(
            "secret", "test-model", "https://api.openai.test/v1", transport=transport
        )
        result = await EviPickAgent(build_mock_registry(), llm_provider=provider).run("想买电脑")
        self.assertEqual(result.intent, Intent.OPEN_ENDED)
        self.assertEqual(result.trace["llm"]["error"], "openai: insufficient balance")
        self.assertNotIn("secret", result.trace["llm"]["error"])


class VerifierTests(unittest.TestCase):
    def test_blocks_untraceable_price(self):
        verdict = Verifier().check(Answer("现在只要 ¥123.45"), EvidenceStore())
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.issues[0].code, "UNTRACEABLE_PRICE")

    def test_price_trace_requires_exact_cents(self):
        evidence = EvidenceStore()
        evidence.add(
            "search",
            "jd_search",
            {"items": [{"sku_id": "1", "current_price_cents": 10000}]},
        )
        verdict = Verifier().check(Answer("当前展示价 ¥100.99"), evidence)
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.issues[0].code, "UNTRACEABLE_PRICE")

    def test_blocks_timing_conflict(self):
        evidence = EvidenceStore()
        evidence.add("timing", "timing_advisor", {"timing_score": "wait"})
        verdict = Verifier().check(
            Answer("时机建议：立即买", TimingScore.BUY_NOW), evidence
        )
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.issues[0].code, "TIMING_CONFLICT")

    def test_blocks_timing_conclusion_without_timing_evidence(self):
        verdict = Verifier().check(
            Answer("建议等待", TimingScore.WAIT), EvidenceStore()
        )
        self.assertFalse(verdict.passed)
        self.assertEqual(
            verdict.issues[0].code,
            "UNTRACEABLE_TIMING_CONCLUSION",
        )

    def test_blocks_untraceable_xhs_link_and_universal_claim(self):
        verdict = Verifier().check(
            Answer(
                "大家都推荐这款：https://www.xiaohongshu.com/explore/fabricated"
            ),
            EvidenceStore(),
        )
        codes = {issue.code for issue in verdict.issues}
        self.assertIn("UNSUPPORTED_GENERALIZATION", codes)
        self.assertIn("UNTRACEABLE_SOURCE_URL", codes)

    def test_blocks_untraceable_jd_link(self):
        verdict = Verifier().check(
            Answer("商品链接：https://item.jd.com/123456.html"), EvidenceStore()
        )
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.issues[0].code, "UNTRACEABLE_SOURCE_URL")

    def test_accepts_xhs_link_from_evidence(self):
        evidence = EvidenceStore()
        evidence.add(
            "xhs_models",
            "xhs_model_extract",
            {
                "models": [
                    {
                        "model": "联想拯救者 Y9000P",
                        "evidence_urls": [
                            "https://www.xiaohongshu.com/explore/real-note"
                        ],
                    }
                ]
            },
        )
        verdict = Verifier().check(
            Answer("代表笔记：https://www.xiaohongshu.com/explore/real-note"),
            evidence,
        )
        self.assertTrue(verdict.passed, verdict.issues)


if __name__ == "__main__":
    unittest.main()
