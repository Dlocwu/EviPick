from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Protocol

from .registry import ToolRegistry, ToolSpec


COMMERCE_SEARCH = "commerce_search"
COMMERCE_SEARCH_MODELS = "commerce_search_models"
COMMERCE_OFFER_DETAILS = "commerce_offer_details"
COMMERCE_PRICE_HISTORY = "commerce_price_history"

COMMERCE_SEARCH_TOOLS = frozenset({COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS})

# 这些名称只在注册器边界为尚未迁移的调用方保留；智能体路由、规划和证据代码
# 统一使用 commerce_*。
LEGACY_COMMERCE_ALIASES = {
    "jd_search": COMMERCE_SEARCH,
    "jd_search_models": COMMERCE_SEARCH_MODELS,
    "jd_price_info": COMMERCE_OFFER_DETAILS,
    "timing_advisor": COMMERCE_PRICE_HISTORY,
}


def canonical_commerce_tool_name(name: str) -> str:
    """在输入边界将旧公开工具名归一化为新名称。"""
    return LEGACY_COMMERCE_ALIASES.get(name, name)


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
    """注册平台无关协议及其临时旧名称别名。"""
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
    register_legacy_commerce_aliases(registry)


def register_legacy_commerce_aliases(registry: ToolRegistry) -> None:
    """暴露旧公开名称，但不允许业务代码依赖它们。"""
    for legacy_name, canonical_name in LEGACY_COMMERCE_ALIASES.items():
        if registry.get(legacy_name) is not None:
            continue
        canonical = registry.get(canonical_name)
        if canonical is None:
            continue
        registry.register(
            ToolSpec(
                legacy_name,
                "[deprecated] %s 的兼容别名" % canonical_name,
                canonical.handler,
                list(canonical.required),
                canonical.risk_level,
                canonical.rate_limit_per_minute,
                dict(canonical.max_items),
            )
        )


def migrate_legacy_registry(registry: ToolRegistry) -> None:
    """为旧集成提供的注册器补充标准名称条目。"""
    for legacy_name, canonical_name in LEGACY_COMMERCE_ALIASES.items():
        if registry.get(canonical_name) is not None:
            continue
        legacy = registry.get(legacy_name)
        if legacy is None:
            continue
        registry.register(
            ToolSpec(
                canonical_name,
                legacy.description,
                legacy.handler,
                list(legacy.required),
                legacy.risk_level,
                legacy.rate_limit_per_minute,
                dict(legacy.max_items),
            )
        )


def register_legacy_alias(
    registry: ToolRegistry,
    legacy_name: str,
    canonical_name: str,
) -> None:
    """在延迟绑定的标准工具注册后，增加一个兼容别名。"""
    canonical = registry.get(canonical_name)
    if canonical is None:
        raise ValueError("canonical tool is not registered: %s" % canonical_name)
    if registry.get(legacy_name) is None:
        registry.register(
            ToolSpec(
                legacy_name,
                "[deprecated] %s 的兼容别名" % canonical_name,
                canonical.handler,
                list(canonical.required),
                canonical.risk_level,
                canonical.rate_limit_per_minute,
                dict(canonical.max_items),
            )
        )


def register_legacy_selected_goods(
    registry: ToolRegistry,
    handler: ToolHandler,
    description: str,
) -> None:
    """将已退出核心协议的京东精选池能力保留在兼容层。"""
    if registry.get("jd_selected_goods") is None:
        registry.register(
            ToolSpec(
                "jd_selected_goods",
                "[deprecated] " + description,
                handler,
                [],
                "READ",
                30,
            )
        )
