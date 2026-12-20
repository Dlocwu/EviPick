import tempfile
import unittest
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from evipick_agent.price.history import PriceHistoryStore


class PriceHistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.today = date.today().isoformat()
        self.yesterday = (date.today() - timedelta(days=1)).isoformat()

    def test_requires_observations_on_two_days_before_claiming_a_low(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PriceHistoryStore(str(Path(directory) / "prices.sqlite3"))
            item = {"sku_id": "1001", "title": "测试商品", "current_price_cents": 10000}
            store.record_items([item], self.yesterday + "T10:00:00+00:00")
            first = store.summaries({"1001": 10000})["1001"]
            self.assertIsNone(first["lowest_price_cents"])
            self.assertEqual(first["history_sample_count"], 1)

            item["current_price_cents"] = 9000
            store.record_items([item], self.today + "T10:00:00+00:00")
            second = store.summaries({"1001": 9000})["1001"]
            self.assertEqual(second["lowest_price_cents"], 9000)
            self.assertEqual(second["lowest_price_date"], self.today)
            self.assertEqual(second["history_distinct_days"], 2)
            self.assertEqual(second["history_days"], 2)
            self.assertTrue(second["is_near_lowest"])

    def test_replaces_duplicate_snapshot_instead_of_inflating_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PriceHistoryStore(str(Path(directory) / "prices.sqlite3"))
            item = {"sku_id": "1001", "current_price_cents": 10000}
            store.record_items([item], self.yesterday + "T10:00:00+00:00")
            store.record_items([item], self.yesterday + "T10:00:00+00:00")
            summary = store.summaries({"1001": 10000})["1001"]
            self.assertEqual(summary["history_sample_count"], 1)

    def test_aggregates_intraday_samples_without_biasing_daily_history(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PriceHistoryStore(str(Path(directory) / "prices.sqlite3"))
            item = {"sku_id": "1001", "title": "测试商品", "current_price_cents": 10000}
            store.record_items([item], self.today + "T01:00:00+08:00")
            item["current_price_cents"] = 9000
            store.record_items([item], self.today + "T12:00:00+08:00")
            item["current_price_cents"] = 9500
            store.record_items([item], self.today + "T23:00:00+08:00")

            history = store.history("1001")
            self.assertEqual(len(history["points"]), 1)
            point = history["points"][0]
            self.assertEqual(point["min_price_cents"], 9000)
            self.assertEqual(point["max_price_cents"], 10000)
            self.assertEqual(point["last_price_cents"], 9500)
            self.assertEqual(point["sample_count"], 3)
            self.assertEqual(history["summary"]["history_daily_count"], 1)
            self.assertEqual(history["summary"]["history_sample_count"], 3)

    def test_external_history_requires_30_dense_days_for_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PriceHistoryStore(str(Path(directory) / "prices.sqlite3"))
            start = date.today() - timedelta(days=29)
            points = [
                {
                    "date": (start + timedelta(days=index)).isoformat(),
                    "price_cents": 10000 + index,
                }
                for index in range(30)
            ]
            imported = store.record_history_points(
                "1001", points, source="manmanbuy_authorized", title="测试商品"
            )
            self.assertEqual(imported, 30)
            summary = store.summaries({"1001": 10029})["1001"]
            self.assertTrue(summary["analysis_ready"])
            self.assertTrue(summary["timing_ready"])
            self.assertEqual(summary["history_quality"], "sufficient")
            self.assertEqual(summary["history_coverage_ratio"], 1.0)
            self.assertEqual(summary["history_sources"], ["manmanbuy_authorized"])
            self.assertEqual(summary["price_percentile"], 1.0)

    def test_summary_can_be_limited_to_search_page_price_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PriceHistoryStore(str(Path(directory) / "prices.sqlite3"))
            item = {"sku_id": "1001", "title": "测试商品", "current_price_cents": 10000}
            store.record_items(
                [item],
                self.yesterday + "T10:00:00+08:00",
                source="commerce_search_page",
            )
            item["current_price_cents"] = 5000
            store.record_items(
                [item],
                self.today + "T10:00:00+08:00",
                source="other_source",
            )

            summary = store.summaries(
                {"1001": 10000},
                source="commerce_search_page",
            )["1001"]
            self.assertEqual(summary["history_sample_count"], 1)
            self.assertEqual(summary["history_sources"], ["commerce_search_page"])
            self.assertIsNone(summary["lowest_price_cents"])

    def test_existing_database_is_migrated_with_source_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "prices.sqlite3")
            with sqlite3.connect(path) as connection:
                connection.execute(
                    """
                    CREATE TABLE price_snapshots (
                        sku_id TEXT NOT NULL,
                        observed_at TEXT NOT NULL,
                        price_cents INTEGER NOT NULL,
                        title TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (sku_id, observed_at)
                    )
                    """
                )
                connection.execute(
                    "INSERT INTO price_snapshots VALUES (?, ?, ?, ?)",
                    ("1001", self.today + "T10:00:00+08:00", 9999, "旧数据"),
                )
            history = PriceHistoryStore(path).history("1001")
            self.assertEqual(history["points"][0]["sources"], ["ebay_browse_api"])


if __name__ == "__main__":
    unittest.main()
