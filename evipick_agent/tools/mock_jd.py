from __future__ import annotations

import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..commerce import register_commerce_tools, register_legacy_selected_goods
from ..models import Goal, Intent, TimingScore
from ..price_monitor import PriceMonitorStore, PriceMonitorTools
from ..registry import ToolRegistry, ToolSpec
from ..relevance import filter_search_result


CATALOG: List[Dict[str, Any]] = [
    {
        "sku_id": "LP-001", "title": "联想 ThinkBook 14 轻薄笔记本电脑（Mock 示例）",
        "brand": "联想", "category": "轻薄本", "current_price_cents": 499900,
        "lowest_price_cents": 479900, "lowest_price_date": "2026-06-18",
        "price_percentile": 0.20, "comment_score": 0.95,
        "features": ["办公", "便携", "轻薄"],
    },
    {
        "sku_id": "LP-002", "title": "华硕 Zenbook 14 轻薄笔记本电脑（Mock 示例）",
        "brand": "华硕", "category": "轻薄本", "current_price_cents": 579900,
        "lowest_price_cents": 549900, "lowest_price_date": "2026-06-18",
        "price_percentile": 0.30, "comment_score": 0.93,
        "features": ["办公", "便携", "轻薄"],
    },
    {
        "sku_id": "LP-003", "title": "Apple MacBook Air 轻薄笔记本电脑（Mock 示例）",
        "brand": "Apple", "category": "轻薄本", "current_price_cents": 699900,
        "lowest_price_cents": 649900, "lowest_price_date": "2026-06-18",
        "price_percentile": 0.35, "comment_score": 0.94,
        "features": ["办公", "便携", "轻薄"],
    },
    {
        "sku_id": "KB-001",
        "title": "Keychron K3 Pro 矮轴无线机械键盘",
        "brand": "Keychron",
        "category": "机械键盘",
        "current_price_cents": 69800,
        "lowest_price_cents": 64900,
        "lowest_price_date": "2026-06-18",
        "price_percentile": 0.22,
        "comment_score": 0.96,
        "features": ["无线", "办公", "浅色", "矮轴"],
        "img_url": "https://example.invalid/kb-001.jpg",
    },
    {
        "sku_id": "KB-002",
        "title": "洛斐小顺 Lite 静音无线机械键盘",
        "brand": "LOFREE",
        "category": "机械键盘",
        "current_price_cents": 56900,
        "lowest_price_cents": 52900,
        "lowest_price_date": "2026-08-20",
        "price_percentile": 0.15,
        "comment_score": 0.93,
        "features": ["静音", "无线", "浅色", "办公"],
        "img_url": "https://example.invalid/kb-002.jpg",
    },
    {
        "sku_id": "KB-003",
        "title": "雷神 ZERO 98 静音轴机械键盘",
        "brand": "雷神",
        "category": "机械键盘",
        "current_price_cents": 39900,
        "lowest_price_cents": 35900,
        "lowest_price_date": "2026-06-01",
        "price_percentile": 0.35,
        "comment_score": 0.91,
        "features": ["静音", "办公"],
        "img_url": "https://example.invalid/kb-003.jpg",
    },
    {
        "sku_id": "HP-001",
        "title": "Sony WH-1000XM6 无线降噪耳机",
        "brand": "Sony",
        "category": "蓝牙耳机",
        "current_price_cents": 289900,
        "lowest_price_cents": 259900,
        "lowest_price_date": "2026-06-18",
        "price_percentile": 0.72,
        "comment_score": 0.97,
        "features": ["无线", "降噪", "通勤"],
        "img_url": "https://example.invalid/hp-001.jpg",
    },
    {
        "sku_id": "HP-002",
        "title": "漫步者 NeoBuds Pro 3 真无线降噪耳机",
        "brand": "漫步者",
        "category": "蓝牙耳机",
        "current_price_cents": 69900,
        "lowest_price_cents": 64900,
        "lowest_price_date": "2026-08-12",
        "price_percentile": 0.18,
        "comment_score": 0.94,
        "features": ["无线", "降噪", "通勤"],
        "img_url": "https://example.invalid/hp-002.jpg",
    },
    {
        "sku_id": "PH-001",
        "title": "Apple iPhone 16 256GB",
        "brand": "Apple",
        "category": "手机",
        "current_price_cents": 659900,
        "lowest_price_cents": 579900,
        "lowest_price_date": "2026-06-18",
        "price_percentile": 0.82,
        "comment_score": 0.95,
        "features": [],
        "img_url": "https://example.invalid/ph-001.jpg",
    },
    {
        "sku_id": "VC-001",
        "title": "石头 P20 Pro 扫地机器人",
        "brand": "石头",
        "category": "扫地机器人",
        "current_price_cents": 329900,
        "lowest_price_cents": 299900,
        "lowest_price_date": "2026-06-18",
        "price_percentile": 0.42,
        "comment_score": 0.95,
        "features": [],
        "img_url": "https://example.invalid/vc-001.jpg",
    },
    {
        "sku_id": "CF-001",
        "title": "德龙全自动意式咖啡机",
        "brand": "德龙",
        "category": "咖啡机",
        "current_price_cents": 169900,
        "lowest_price_cents": 149900,
        "lowest_price_date": "2026-05-30",
        "price_percentile": 0.48,
        "comment_score": 0.92,
        "features": [],
        "img_url": "https://example.invalid/cf-001.jpg",
    },
]

CATEGORY_DISCOUNTS = {
    "机械键盘": 0.15,
    "蓝牙耳机": 0.15,
    "手机": 0.12,
    "扫地机器人": 0.20,
    "咖啡机": 0.18,
    "other": 0.10,
}


class MockCommerceAdapter:
    """供测试和离线演示使用的确定性开发适配器。"""

    def __init__(self, today: Optional[date] = None) -> None:
        self.today = today or date.today()
        self.catalog = [dict(item) for item in CATALOG]

    async def search(
        self,
        keyword: str,
        price_min: Optional[int] = None,
        price_max: Optional[int] = None,
        sort_by: str = "comment_score",
        page_size: int = 20,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        keyword_lower = keyword.lower().strip()
        laptop_query = bool(re.fullmatch(
            r"(?:轻薄|办公|商务|便携)?(?:本|笔记本(?:电脑)?|电脑)|"
            r"(?:(?:thin(?: and light)?|lightweight|office|business)\s+)?"
            r"(?:laptops?|notebooks?|ultrabooks?|computers?)", keyword_lower
        ))
        matches = [
            item for item in self.catalog
            if item["category"].lower() in keyword_lower
            or keyword_lower in item["title"].lower()
            or (len(keyword_lower) >= 2 and keyword_lower[-2:] in item["title"].lower())
            or any(token in item["title"].lower() for token in keyword_lower.split() if len(token) > 1)
            or (laptop_query and item["category"] == "轻薄本")
            or keyword_lower == item["sku_id"].lower()
        ]
        # An empty search must stay empty, rather than become the entire catalog.
        if not keyword_lower:
            matches = []
        matches = filter_search_result(
            {"items": matches}, Goal(keyword, Intent.PRODUCT_RECOMMEND, keyword=keyword)
        )["items"]
        if price_min is not None:
            matches = [item for item in matches if item["current_price_cents"] >= price_min]
        if price_max is not None:
            matches = [item for item in matches if item["current_price_cents"] <= price_max]
        reverse = sort_by != "price_asc"
        key = "current_price_cents" if sort_by.startswith("price") else "comment_score"
        matches.sort(key=lambda item: item[key], reverse=reverse)
        fields = ["sku_id", "title", "brand", "category", "current_price_cents", "comment_score", "features", "img_url", "material_url"]
        return {
            "items": [
                {**{key: item.get(key) for key in fields}, "currency": "CNY"}
                for item in matches[: min(page_size, 30)]
            ],
            "source": "mock_jd", "currency": "CNY",
        }

    async def offer_details(
        self, sku_ids: List[str], _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        requested = set(sku_ids[:100])
        prices: Dict[str, Any] = {}
        for item in self.catalog:
            if item["sku_id"] not in requested:
                continue
            prices[item["sku_id"]] = {
                "currency": "CNY",
                "current_price_cents": item["current_price_cents"],
                "lowest_price_cents": item["lowest_price_cents"],
                "lowest_price_date": item["lowest_price_date"],
                "price_percentile": item["price_percentile"],
                "history_days": 180,
                "coupons": [],
                "is_near_lowest": item["current_price_cents"] <= item["lowest_price_cents"] * 1.05,
                "observed_at": datetime.combine(self.today, datetime.min.time()).isoformat(),
            }
        return {"prices": prices, "source": "mock_jd", "currency": "CNY"}

    async def price_info(
        self, sku_ids: List[str], _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.offer_details(sku_ids, _idempotency_key=_idempotency_key)

    async def selected_goods(self, _idempotency_key: str = "", **kwargs: Any) -> Dict[str, Any]:
        size = min(int(kwargs.get("page_size", 20)), 50)
        items = sorted(self.catalog, key=lambda item: item["price_percentile"])
        return {"items": items[:size], "source": "mock_jd"}

    async def price_history(
        self, sku_id: str, category: str, _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        item = next((row for row in self.catalog if row["sku_id"] == sku_id), None)
        if item is None:
            raise ValueError("unknown sku_id: %s" % sku_id)
        promotion_name, promotion_date = _next_promotion(self.today)
        days_until = (promotion_date - self.today).days
        percentile = float(item["price_percentile"])
        discount = CATEGORY_DISCOUNTS.get(category, CATEGORY_DISCOUNTS["other"])
        score = _timing_score(percentile, days_until, discount)
        reasons = {
            TimingScore.BUY_NOW: "当前价格处于历史低价区，且距离下一次大促较远。",
            TimingScore.OK_TO_BUY: "当前价格处于历史正常区间，没有明显的等待收益。",
            TimingScore.WAIT: "当前价格不在低价区，结合下一次大促，等待可能更合适。",
            TimingScore.STRONGLY_WAIT: "当前价格处于历史偏高区且临近大促，等待价值较高。",
        }
        return {
            "timing_score": score.value,
            "price_position": percentile,
            "next_promotion": {"name": promotion_name, "days_until": days_until},
            "category_avg_discount": discount,
            "reasoning": reasons[score],
            "sku_id": sku_id,
        }

    async def timing_advisor(
        self, sku_id: str, category: str, _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.price_history(
            sku_id, category, _idempotency_key=_idempotency_key
        )


def _timing_score(percentile: float, days_until: int, avg_discount: float) -> TimingScore:
    if percentile > 0.70 and days_until < 30:
        return TimingScore.STRONGLY_WAIT
    if percentile <= 0.20 and days_until > 30:
        return TimingScore.BUY_NOW
    if percentile > 0.70 or (days_until <= 30 and avg_discount >= 0.10):
        return TimingScore.WAIT
    return TimingScore.OK_TO_BUY


def _next_promotion(today: date):
    candidates = [
        ("618", date(today.year, 6, 18)),
        ("双十一", date(today.year, 11, 11)),
        ("双十二", date(today.year, 12, 12)),
        ("618", date(today.year + 1, 6, 18)),
    ]
    return next((name, day) for name, day in candidates if day >= today)


def build_mock_registry(
    today: Optional[date] = None,
    monitor_db_path: Optional[str] = None,
) -> ToolRegistry:
    tools = MockCommerceAdapter(today=today)
    registry = ToolRegistry()
    register_commerce_tools(registry, tools, provider_label="离线演示商品源")
    register_legacy_selected_goods(registry, tools.selected_goods, "查询精选好价")
    default_db = Path(__file__).resolve().parents[2] / ".evipick" / "price_history.sqlite3"
    monitor_store = PriceMonitorStore(
        monitor_db_path
        or os.environ.get("EVIPICK_PRICE_HISTORY_DB", str(default_db))
    )
    monitor_tools = PriceMonitorTools(monitor_store)
    registry.register(
        ToolSpec(
            "price_monitor_create",
            "持久化商品降价监控任务",
            monitor_tools.create,
            ["sku_id", "title", "target_price_cents", "current_price_cents"],
            "WRITE",
        )
    )
    return registry


# 为测试和第三方调用方保留导入兼容性。
MockJdTools = MockCommerceAdapter
