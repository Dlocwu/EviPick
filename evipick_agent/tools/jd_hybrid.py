from __future__ import annotations

from typing import Any, Dict, Optional

from ..commerce import register_commerce_tools, register_legacy_selected_goods
from ..price_monitor import PriceMonitorStore, PriceMonitorTools
from ..registry import ToolRegistry, ToolSpec
from .jd_ant_planet import (
    AntPlanetJDConfig,
    AntPlanetJDTools,
    AntPlanetTransport,
    JDSearchWithBrowserFallback,
)
from .jd_browser import CLIRunner, JDBrowserConfig, JDBrowserTools
from .jd_union import JDTransport, JDUnionClient, JDUnionConfig, JDUnionTools


class JDCommerceAdapter:
    """优先使用蚂蚁星球，并以明确获得授权的京东浏览器作为降级方案。

    联盟 API 继续提供精选池、推广链接等非价格辅助能力。搜索和价格证据会保留
    来源标记，确保聚合参考价不会伪装成京东页面价格。
    """

    def __init__(self, union: JDUnionTools, browser: Any) -> None:
        self.union = union
        self.browser = browser
        self.history_store = union.history_store or browser.history_store

    async def search(self, **kwargs: Any) -> Dict[str, Any]:
        result = await self.browser.search(**kwargs)
        if result.get("source") not in {"ant_planet_jd_public"}:
            result["source"] = "jd_browser_search_page"
            result.setdefault("fallback_used", False)
            result["price_source"] = "jd_search_page"
        return result

    async def offer_details(self, **kwargs: Any) -> Dict[str, Any]:
        handler = getattr(self.browser, "offer_details", None) or getattr(
            self.browser, "price_info"
        )
        result = await handler(**kwargs)
        if result.get("source") not in {"ant_planet_jd_public"}:
            result["price_source"] = "jd_search_page"
            result["price_scope"] = "search_page_display_price"
        return result

    async def price_info(self, **kwargs: Any) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.offer_details(**kwargs)

    async def selected_goods(self, **kwargs: Any) -> Dict[str, Any]:
        return await self.union.selected_goods(**kwargs)

    async def promo_link(self, **kwargs: Any) -> Dict[str, Any]:
        return await self.union.promo_link(**kwargs)

    async def price_history(self, **kwargs: Any) -> Dict[str, Any]:
        handler = getattr(self.browser, "price_history", None) or getattr(
            self.browser, "timing_advisor"
        )
        return await handler(**kwargs)

    async def timing_advisor(self, **kwargs: Any) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.price_history(**kwargs)

    def health(self) -> Dict[str, Any]:
        browser = self.browser.health()
        return {
            "status": "ready",
            "union_api_configured": True,
            "union_search_enabled": False,
            "union_price_enabled": False,
            "union_search_error": None,
            "union_price_error": None,
            "browser_fallback_ready": browser.get("status") == "ready",
            "browser_connected": browser.get("browser_connected", False),
            "ant_planet_ready": browser.get("ant_planet_ready", False),
            "ant_planet_provider": browser.get("ant_planet_provider"),
            "history_enabled": self.history_store is not None,
        }


def build_jd_hybrid_registry(
    union_config: Optional[JDUnionConfig] = None,
    browser_config: Optional[JDBrowserConfig] = None,
    transport: Optional[JDTransport] = None,
    runner: Optional[CLIRunner] = None,
    ant_planet_config: Optional[AntPlanetJDConfig] = None,
    ant_planet_transport: Optional[AntPlanetTransport] = None,
) -> ToolRegistry:
    resolved_union = union_config or JDUnionConfig.from_env()
    resolved_browser = browser_config or JDBrowserConfig.from_env()
    union = JDUnionTools(
        JDUnionClient(resolved_union, transport=transport),
        site_id=resolved_union.site_id,
        elite_id=resolved_union.elite_id,
        history_db_path=resolved_union.history_db_path,
    )
    resolved_ant_planet = ant_planet_config or AntPlanetJDConfig.from_env()
    ant_planet = AntPlanetJDTools(
        resolved_ant_planet,
        transport=ant_planet_transport,
    )
    raw_browser = JDBrowserTools(resolved_browser, runner=runner)
    browser = JDSearchWithBrowserFallback(ant_planet, raw_browser)
    tools = JDCommerceAdapter(union, browser)
    registry = ToolRegistry()
    register_commerce_tools(registry, tools, provider_label="京东商品源")
    register_legacy_selected_goods(registry, tools.selected_goods, "查询京粉精选商品")
    registry.register(ToolSpec("jd_promo_link", "通过联盟 API 生成推广链接", tools.promo_link, ["sku_id"], "LOW", 60))
    history_path = resolved_union.history_db_path or resolved_browser.history_db_path
    if history_path:
        monitor_tools = PriceMonitorTools(PriceMonitorStore(history_path))
        registry.register(
            ToolSpec(
                "price_monitor_create",
                "持久化京东商品降价监控任务",
                monitor_tools.create,
                ["sku_id", "title", "target_price_cents", "current_price_cents"],
                "WRITE",
            )
        )
    return registry


# 为使用旧实现名称的调用方保留导入兼容性。
JDHybridTools = JDCommerceAdapter
