import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.price.monitor import PriceMonitorStore, check_active_monitors
from evipick_agent.tools import build_mock_registry


class PriceMonitorStoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "prices.sqlite3")
        self.store = PriceMonitorStore(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_is_idempotent_and_cancel_is_persistent(self):
        first = self.store.create("1001", "测试商品", 50000, 69900)
        second = self.store.create("1001", "测试商品新标题", 50000, 68900)
        self.assertEqual(first["monitor_id"], second["monitor_id"])
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(second["current_price_cents"], 68900)
        self.assertTrue(self.store.cancel(first["monitor_id"]))
        self.assertEqual(self.store.get(first["monitor_id"])["status"], "cancelled")

    async def test_check_marks_target_as_triggered(self):
        task = self.store.create("1001", "测试商品", 50000, 69900)

        async def search(**kwargs):
            self.assertEqual(kwargs["keyword"], "1001")
            return {
                "items": [{"sku_id": "1001", "current_price_cents": 49900}],
                "observed_at": "2026-09-16T12:00:00+00:00",
            }

        result = await check_active_monitors(self.store, search)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["triggered"], 1)
        updated = self.store.get(task["monitor_id"])
        self.assertEqual(updated["status"], "triggered")
        self.assertEqual(updated["current_price_cents"], 49900)
        self.assertIsNotNone(updated["triggered_at"])

    async def test_cancellation_during_price_fetch_remains_cancelled(self):
        task = self.store.create("1001", "测试商品", 50000, 69900)

        async def search(**kwargs):
            self.store.cancel(task["monitor_id"])
            return {"items": [{"sku_id": "1001", "current_price_cents": 49900}]}

        result = await check_active_monitors(self.store, search)
        self.assertEqual(result["triggered"], 0)
        updated = self.store.get(task["monitor_id"])
        self.assertEqual(updated["status"], "cancelled")
        self.assertEqual(updated["current_price_cents"], 69900)
        self.assertIsNone(updated["triggered_at"])

    def test_cancellation_between_read_and_update_is_preserved(self):
        task = self.store.create("1001", "测试商品", 50000, 69900)
        get = self.store.get
        first_read = True

        def get_then_cancel(monitor_id):
            nonlocal first_read
            row = get(monitor_id)
            if first_read:
                first_read = False
                self.store.cancel(monitor_id)
            return row

        with patch.object(self.store, "get", side_effect=get_then_cancel):
            updated = self.store.record_check(task["monitor_id"], current_price_cents=49900)
        self.assertEqual(updated["status"], "cancelled")
        self.assertIsNone(updated["triggered_at"])

    def test_cancelled_monitor_ignores_late_fetch_errors(self):
        task = self.store.create("1001", "测试商品", 50000, 69900)
        self.store.cancel(task["monitor_id"])
        updated = self.store.record_check(task["monitor_id"], error="late failure")
        self.assertEqual(updated["status"], "cancelled")
        self.assertIsNone(updated["last_error"])

    async def test_agent_creates_monitor_and_missing_target_is_clarified(self):
        agent = EviPickAgent(
            build_mock_registry(monitor_db_path=self.db_path),
            data_source="mock_ebay",
        )
        result = await agent.run("机械键盘降到600元提醒我")
        self.assertTrue(result.verified, result.issues)
        self.assertIn("降价监控已创建", result.answer)
        self.assertIn("¥600.00", result.answer)
        self.assertEqual(result.trace["tools"][-1], "price_monitor_create")
        self.assertEqual(len(self.store.list("active")), 1)

        clarification = await agent.run("机械键盘降价提醒我")
        self.assertTrue(clarification.verified, clarification.issues)
        self.assertIn("希望降到多少元", clarification.answer)
        self.assertEqual(clarification.trace["tools"], [])


if __name__ == "__main__":
    unittest.main()
