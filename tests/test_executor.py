import unittest

from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.core.executor import PlanExecutor
from evipick_agent.core.models import (
    Plan,
    PlanStep,
    Ref,
)
from evipick_agent.core.registry import ToolRegistry, ToolSpec


class LocalReplanExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_reference_resolution_failure_is_recorded_before_tool_call(self):
        called = False

        async def search(_idempotency_key=""):
            return {"items": []}

        async def extract(notes, _idempotency_key=""):
            nonlocal called
            called = True
            return {"models": notes}

        registry = ToolRegistry()
        registry.register(ToolSpec("search", "search", search))
        registry.register(ToolSpec("extract", "extract", extract, ["notes"]))
        plan = Plan(
            [
                PlanStep("search", "search", {}, [], "搜索"),
                PlanStep(
                    "models",
                    "extract",
                    {"notes": Ref("search", "missing")},
                    ["search"],
                    "提取",
                )
            ]
        )
        executor = PlanExecutor(registry, max_retries=0)
        evidence = EvidenceStore()
        result = await executor.execute(plan, "run", evidence)
        self.assertIn("models", result.errors)
        self.assertIn("missing", result.errors["models"])
        self.assertFalse(called)

    async def test_reuses_successful_read_step_and_reruns_failed_descendant(self):
        calls = {"search": 0, "prices": 0}

        async def search(keyword, _idempotency_key=""):
            del keyword, _idempotency_key
            calls["search"] += 1
            return {"items": [{"sku_id": "sku-1", "current_price_cents": 10000}]}

        async def prices(sku_ids, _idempotency_key=""):
            del _idempotency_key
            calls["prices"] += 1
            if calls["prices"] == 1:
                raise RuntimeError("temporary price failure")
            return {
                "prices": {
                    sku_id: {"current_price_cents": 10000}
                    for sku_id in sku_ids
                }
            }

        registry = ToolRegistry()
        registry.register(ToolSpec("commerce_search", "search", search, ["keyword"]))
        registry.register(ToolSpec("commerce_offer_details", "prices", prices, ["sku_ids"]))
        executor = PlanExecutor(registry, max_retries=0)
        plan = Plan(
            [
                PlanStep("search", "commerce_search", {"keyword": "耳机"}, [], "搜索"),
                PlanStep(
                    "prices",
                    "commerce_offer_details",
                    {"sku_ids": Ref("search", "items.*.sku_id")},
                    ["search"],
                    "价格",
                ),
            ]
        )
        first_evidence = EvidenceStore()
        first = await executor.execute(plan, "run", first_evidence)
        self.assertEqual(first.executed_steps, ["search", "prices"])
        self.assertIn("prices", first.errors)

        second_evidence = EvidenceStore()
        second = await executor.execute(
            plan,
            "run",
            second_evidence,
            previous_plan=plan,
            previous_execution=first,
            previous_evidence=first_evidence,
        )
        self.assertEqual(second.reused_steps, ["search"])
        self.assertEqual(second.executed_steps, ["prices"])
        self.assertFalse(second.errors)
        self.assertEqual(calls, {"search": 1, "prices": 2})
        self.assertEqual(second_evidence.result_data("search")["items"][0]["sku_id"], "sku-1")

    async def test_changed_parent_invalidates_its_descendants(self):
        calls = {"search": 0, "prices": 0}

        async def search(keyword, _idempotency_key=""):
            del _idempotency_key
            calls["search"] += 1
            return {"items": [{"sku_id": keyword, "current_price_cents": 10000}]}

        async def prices(sku_ids, _idempotency_key=""):
            del _idempotency_key
            calls["prices"] += 1
            return {"prices": {sku_id: {"current_price_cents": 10000} for sku_id in sku_ids}}

        registry = ToolRegistry()
        registry.register(ToolSpec("commerce_search", "search", search, ["keyword"]))
        registry.register(ToolSpec("commerce_offer_details", "prices", prices, ["sku_ids"]))
        executor = PlanExecutor(registry, max_retries=0)

        def make_plan(keyword):
            return Plan(
                [
                    PlanStep("search", "commerce_search", {"keyword": keyword}, [], "搜索"),
                    PlanStep(
                        "prices",
                        "commerce_offer_details",
                        {"sku_ids": Ref("search", "items.*.sku_id")},
                        ["search"],
                        "价格",
                    ),
                ]
            )

        old_plan = make_plan("旧关键词")
        old_evidence = EvidenceStore()
        old_execution = await executor.execute(old_plan, "run", old_evidence)
        new_plan = make_plan("新关键词")
        new_evidence = EvidenceStore()
        new_execution = await executor.execute(
            new_plan,
            "run",
            new_evidence,
            previous_plan=old_plan,
            previous_execution=old_execution,
            previous_evidence=old_evidence,
        )
        self.assertEqual(new_execution.reused_steps, [])
        self.assertEqual(new_execution.executed_steps, ["search", "prices"])
        self.assertEqual(calls, {"search": 2, "prices": 2})


if __name__ == "__main__":
    unittest.main()
