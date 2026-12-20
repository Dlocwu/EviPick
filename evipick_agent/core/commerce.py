from __future__ import annotations

from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Protocol,
)

from .registry import ToolRegistry, ToolSpec


COMMERCE_SEARCH = "commerce_search"
COMMERCE_SEARCH_MODELS = "commerce_search_models"
COMMERCE_OFFER_DETAILS = "commerce_offer_details"
COMMERCE_PRICE_HISTORY = "commerce_price_history"

COMMERCE_SEARCH_TOOLS = frozenset({COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS})


def canonical_commerce_tool_name(name: str) -> str:
    """商品工具名称统一使用 commerce_*。"""
    return name


class CommerceAdapter(Protocol):
    """供智能体商品工具层使用的平台无关协议。"""

    async def search(self, **kwargs: Any) -> Dict[str, Any]: ...

    async def offer_details(self, **kwargs: Any) -> Dict[str, Any]: ...

    async def price_history(self, **kwargs: Any) -> Dict[str, Any]: ...


ToolHandler = Callable[..., Awaitable[Dict[str, Any]]]


def register_commerce_tools(
    registry: ToolRegistry,
    adapter: CommerceAdapter,
    *,
    provider_label: str,
    search_rate_limit: int = 30,
    offer_rate_limit: int = 60,
) -> None:
    """注册平台无关的商品搜索与价格证据工具。"""
    registry.register(
        ToolSpec(
            COMMERCE_SEARCH,
            "在%s搜索候选商品" % provider_label,
            adapter.search,
            ["keyword"],
            "READ",
            search_rate_limit,
        )
    )
    registry.register(
        ToolSpec(
            COMMERCE_OFFER_DETAILS,
            "读取%s候选商品的报价与价格证据" % provider_label,
            adapter.offer_details,
            ["sku_ids"],
            "READ",
            offer_rate_limit,
            {"sku_ids": 100},
        )
    )
    registry.register(
        ToolSpec(
            COMMERCE_PRICE_HISTORY,
            "基于%s价格历史判断价格位置与购买时机" % provider_label,
            adapter.price_history,
            ["sku_id", "category"],
            "READ",
        )
    )
