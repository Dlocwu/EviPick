from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from ..commerce import register_commerce_tools
from ..registry import ToolRegistry, ToolSpec
from ..price_history import PriceHistoryStore
from ..price_monitor import PriceMonitorStore, PriceMonitorTools
from ..models import TimingScore
from ..observability import logger

CLIRunner = Callable[[Sequence[str], float], Dict[str, Any]]


class JDBrowserError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False, code: str = "BROWSER_ERROR") -> None:
        super().__init__("%s: %s" % (code, message))
        self.retryable = retryable
        self.code = code


@dataclass(frozen=True)
class JDBrowserConfig:
    cli_path: str
    session_name: str = "evipick-jd"
    browser: str = "chrome"
    profile_dir: Optional[str] = None
    homepage: str = "https://www.jd.com/"
    timeout_seconds: float = 45.0
    min_interval_seconds: float = 8.0
    interval_jitter_seconds: float = 4.0
    history_db_path: Optional[str] = None
    cache_ttl_seconds: float = 300.0

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", self.session_name):
            raise ValueError("EVIPICK_JD_BROWSER_SESSION contains invalid characters")
        if self.browser not in {"chrome", "msedge"}:
            raise ValueError("EVIPICK_JD_BROWSER must be chrome or msedge")
        if not self.homepage.startswith("https://"):
            raise ValueError("EVIPICK_JD_BROWSER_HOME must use HTTPS")
        if self.min_interval_seconds < 0:
            raise ValueError("EVIPICK_JD_BROWSER_MIN_INTERVAL_SECONDS must be non-negative")
        if self.interval_jitter_seconds < 0:
            raise ValueError("EVIPICK_JD_BROWSER_INTERVAL_JITTER_SECONDS must be non-negative")
        if self.cache_ttl_seconds < 0:
            raise ValueError("EVIPICK_JD_BROWSER_CACHE_TTL_SECONDS must be non-negative")

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "JDBrowserConfig":
        env = os.environ if environ is None else environ
        configured = env.get("EVIPICK_PLAYWRIGHT_CLI", "").strip()
        default_history = Path(__file__).resolve().parents[2] / ".evipick" / "price_history.sqlite3"
        return cls(
            cli_path=configured or _default_cli_path(),
            session_name=env.get("EVIPICK_JD_BROWSER_SESSION", "evipick-jd").strip(),
            browser=env.get("EVIPICK_JD_BROWSER", "chrome").strip(),
            profile_dir=env.get(
                "EVIPICK_JD_BROWSER_PROFILE",
                str(Path.home() / ".evipick" / "browser" / "jd"),
            ).strip(),
            homepage=env.get("EVIPICK_JD_BROWSER_HOME", "https://www.jd.com/").strip(),
            timeout_seconds=float(env.get("EVIPICK_JD_BROWSER_TIMEOUT_SECONDS", "45")),
            min_interval_seconds=float(env.get("EVIPICK_JD_BROWSER_MIN_INTERVAL_SECONDS", "8")),
            interval_jitter_seconds=float(
                env.get("EVIPICK_JD_BROWSER_INTERVAL_JITTER_SECONDS", "4")
            ),
            history_db_path=env.get("EVIPICK_PRICE_HISTORY_DB", str(default_history)).strip() or None,
            cache_ttl_seconds=float(env.get("EVIPICK_JD_BROWSER_CACHE_TTL_SECONDS", "300")),
        )


class JDBrowserTools:
    """在隔离且持久化的无头浏览器中执行低频京东搜索。"""

    def __init__(self, config: JDBrowserConfig, runner: Optional[CLIRunner] = None) -> None:
        self.config = config
        self.runner = runner or _default_cli_runner
        self._price_cache: Dict[str, Dict[str, Any]] = {}
        self._browser_lock = threading.Lock()
        self._last_browser_call = 0.0
        self._history = PriceHistoryStore(config.history_db_path) if config.history_db_path else None
        self.history_store = self._history
        self._search_cache: Dict[str, tuple] = {}

    async def search(
        self,
        keyword: str,
        price_min: Optional[int] = None,
        price_max: Optional[int] = None,
        sort_by: str = "comment_score",
        page_size: int = 20,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        cleaned_keyword = keyword.strip()
        if not cleaned_keyword:
            raise ValueError("keyword is required")
        requested_sku = _extract_sku(cleaned_keyword)
        search_keyword = requested_sku or cleaned_keyword
        limit = min(max(int(page_size), 1), 30)
        payload, cache_hit = await asyncio.to_thread(
            self._fetch_payload_serialized,
            requested_sku,
            search_keyword,
            limit,
        )
        raw_items = payload.get("items", [])
        if not isinstance(raw_items, list):
            raise JDBrowserError("JD browser search returned invalid items")
        items = [_normalize_item(item) for item in raw_items if isinstance(item, dict)]
        items = [item for item in items if item.get("sku_id") and item.get("current_price_cents") is not None]
        unfiltered_count = len(items)
        if not requested_sku:
            items = [
                item for item in items
                if item.get("stock_available") is not False
                and item.get("deliveryable") is not False
                and _matches_keyword(item["title"], search_keyword)
            ]
        history: Dict[str, Dict[str, Any]] = {}
        if self._history:
            self._history.record_items(
                items,
                payload.get("observed_at"),
                source="jd_search_page",
            )
            history = self._history.summaries(
                {item["sku_id"]: item["current_price_cents"] for item in items},
                source="jd_search_page",
            )
        if requested_sku:
            items = [item for item in items if item["sku_id"] == requested_sku]
        if price_min is not None:
            items = [item for item in items if item["current_price_cents"] >= price_min]
        if price_max is not None:
            items = [item for item in items if item["current_price_cents"] <= price_max]
        if sort_by == "price_asc":
            items.sort(key=lambda item: item["current_price_cents"])
        elif sort_by == "price_desc":
            items.sort(key=lambda item: item["current_price_cents"], reverse=True)
        for item in items:
            sku_id = item["sku_id"]
            historical = history.get(sku_id, {})
            self._price_cache[sku_id] = {
                "current_price_cents": item["current_price_cents"],
                "original_price_cents": item.get("original_price_cents"),
                "price_source": "jd_search_page",
                "source_url": item.get("material_url"),
                "lowest_price_cents": historical.get("lowest_price_cents"),
                "lowest_price_date": historical.get("lowest_price_date"),
                "price_percentile": historical.get("price_percentile"),
                "coupons": [],
                "is_near_lowest": historical.get("is_near_lowest", False),
                "history_days": historical.get("history_days"),
                "history_sample_count": historical.get("history_sample_count", 0),
                "history_distinct_days": historical.get("history_distinct_days", 0),
                "history_daily_count": historical.get("history_daily_count", 0),
                "history_coverage_ratio": historical.get("history_coverage_ratio", 0.0),
                "history_quality": historical.get("history_quality", "no_data"),
                "history_sources": historical.get("history_sources", []),
                "analysis_ready": historical.get("analysis_ready", False),
                "timing_ready": historical.get("timing_ready", False),
                "observed_at": payload.get("observed_at"),
            }
        return {
            "items": items[:limit],
            "source": "jd_browser_playwright",
            "price_source": "jd_search_page",
            "price_scope": "search_page_display_price",
            "browser_mode": "headless_persistent",
            "total_count": payload.get("total_count", len(items)),
            "observed_at": payload.get("observed_at"),
            "cache_hit": cache_hit,
            "filtered_count": unfiltered_count - len(items),
            "candidate_count": len(items),
            "delivery_region": payload.get("delivery_region"),
            "warning": "local_history_samples_may_be_insufficient",
        }

    async def offer_details(self, sku_ids: List[str], _idempotency_key: str = "") -> Dict[str, Any]:
        prices = {
            str(sku_id): self._price_cache[str(sku_id)]
            for sku_id in sku_ids[:100]
            if str(sku_id) in self._price_cache
        }
        return {
            "prices": prices,
            "source": "jd_browser_playwright",
            "price_source": "jd_search_page",
            "price_scope": "search_page_display_price",
            "browser_mode": "headless_persistent",
            "warning": "search_page_price_may_differ_from_checkout;local_history_samples_may_be_insufficient",
        }

    async def price_info(
        self, sku_ids: List[str], _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.offer_details(sku_ids, _idempotency_key=_idempotency_key)

    async def price_history(
        self,
        sku_id: str,
        category: str,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        price = self._price_cache.get(str(sku_id), {})
        percentile = price.get("price_percentile")
        distinct_days = price.get("history_distinct_days", 0)
        if not isinstance(percentile, (int, float)) or not price.get("timing_ready"):
            raise JDBrowserError(
                "at least 30 sufficiently dense days of price history are required for timing advice",
                code="HISTORY_INSUFFICIENT",
            )
        today = date.today()
        promotion_name, promotion_date = _next_promotion(today)
        days_until = (promotion_date - today).days
        discount = CATEGORY_DISCOUNTS.get(category, CATEGORY_DISCOUNTS["other"])
        score = _timing_score(float(percentile), days_until, discount)
        reasons = {
            TimingScore.BUY_NOW: "本地价格处于低价区，且距离下一次大促较远。",
            TimingScore.OK_TO_BUY: "本地价格处于正常区间，没有明显的等待收益。",
            TimingScore.WAIT: "本地价格不在低价区，结合下一次大促，等待可能更合适。",
            TimingScore.STRONGLY_WAIT: "本地价格处于偏高区且临近大促，等待价值较高。",
        }
        return {
            "timing_score": score.value,
            "price_position": float(percentile),
            "next_promotion": {"name": promotion_name, "days_until": days_until},
            "category_avg_discount": discount,
            "reasoning": reasons[score],
            "sku_id": str(sku_id),
            "history_distinct_days": distinct_days,
            "history_quality": price.get("history_quality"),
        }

    async def timing_advisor(
        self, sku_id: str, category: str, _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.price_history(
            sku_id, category, _idempotency_key=_idempotency_key
        )

    def health(self) -> Dict[str, Any]:
        try:
            with self._browser_lock:
                listing = self.runner([self.config.cli_path, "--json", "--raw", "list"], 10.0)
            browsers = listing.get("browsers", [])
            connected = any(
                item.get("name") == self.config.session_name and item.get("status") == "open"
                for item in browsers
                if isinstance(item, dict)
            )
            return {
                "status": "ready",
                "browser_session": self.config.session_name,
                "browser_connected": connected,
                "browser_mode": "headless_persistent",
                "profile_ready": Path(self._profile_dir()).exists(),
                "history_enabled": self._history is not None,
            }
        except Exception as exc:
            return {
                "status": "degraded",
                "browser_session": self.config.session_name,
                "browser_connected": False,
                "browser_mode": "headless_persistent",
                "profile_ready": Path(self._profile_dir()).exists(),
                "history_enabled": self._history is not None,
                "error": getattr(exc, "code", type(exc).__name__),
            }

    def _fetch_payload_serialized(
        self,
        requested_sku: Optional[str],
        search_keyword: str,
        limit: int,
    ) -> tuple:
        cache_key = "%s:%s:%d" % ("sku" if requested_sku else "search", search_keyword, limit)
        with self._browser_lock:
            cached = self._search_cache.get(cache_key)
            if cached and time.monotonic() - cached[0] <= self.config.cache_ttl_seconds:
                return cached[1], True
            target_interval = self.config.min_interval_seconds + random.uniform(
                0.0, self.config.interval_jitter_seconds
            )
            delay = target_interval - (time.monotonic() - self._last_browser_call)
            if delay > 0:
                logger("jd").info(
                    "browser.throttle wait_ms=%d policy=account_protection",
                    int(delay * 1000),
                )
                time.sleep(delay)
            try:
                self._ensure_attached()
                operation = (
                    (lambda: self._run_product(requested_sku))
                    if requested_sku
                    else (lambda: self._run_search(search_keyword, limit))
                )
                try:
                    payload = operation()
                except JDBrowserError as exc:
                    if exc.code != "BROWSER_SESSION_LOST":
                        raise
                    self._reattach()
                    payload = operation()
                self._search_cache[cache_key] = (time.monotonic(), payload)
                return payload, False
            finally:
                self._last_browser_call = time.monotonic()

    def _ensure_attached(self) -> None:
        listing = self.runner([self.config.cli_path, "--json", "--raw", "list"], 10.0)
        browsers = listing.get("browsers", [])
        if any(
            item.get("name") == self.config.session_name and item.get("status") == "open"
            for item in browsers
            if isinstance(item, dict)
        ):
            return
        self._open_headless()

    def _reattach(self) -> None:
        try:
            self.runner(
                [
                    self.config.cli_path,
                    "-s=%s" % self.config.session_name,
                    "--json",
                    "--raw",
                    "close",
                ],
                10.0,
            )
        except JDBrowserError:
            pass
        self._open_headless()

    def _open_headless(self) -> None:
        profile_dir = self._profile_dir()
        Path(profile_dir).mkdir(parents=True, exist_ok=True)
        self.runner(
            [
                self.config.cli_path,
                "-s=%s" % self.config.session_name,
                "--json",
                "--raw",
                "open",
                self.config.homepage,
                "--browser",
                self.config.browser,
                "--persistent",
                "--profile",
                profile_dir,
                "--idle-timeout",
                "0",
            ],
            self.config.timeout_seconds,
        )

    def _profile_dir(self) -> str:
        return self.config.profile_dir or str(Path.home() / ".evipick" / "browser" / "jd")

    def _run_search(self, keyword: str, page_size: int) -> Dict[str, Any]:
        code = _search_code(keyword, page_size)
        output = self.runner(
            [
                self.config.cli_path,
                "-s=%s" % self.config.session_name,
                "--json",
                "--raw",
                "run-code",
                code,
            ],
            self.config.timeout_seconds,
        )
        raw_result = output.get("result")
        if not isinstance(raw_result, str):
            raise JDBrowserError(output.get("error") or "Playwright returned no result")
        try:
            result = json.loads(raw_result)
        except json.JSONDecodeError as exc:
            raise JDBrowserError("Playwright returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise JDBrowserError("Playwright search result must be an object")
        return result

    def _run_product(self, sku_id: str) -> Dict[str, Any]:
        output = self.runner(
            [
                self.config.cli_path,
                "-s=%s" % self.config.session_name,
                "--json",
                "--raw",
                "run-code",
                _product_code(sku_id),
            ],
            self.config.timeout_seconds,
        )
        raw_result = output.get("result")
        if not isinstance(raw_result, str):
            raise JDBrowserError(output.get("error") or "Playwright returned no product result")
        try:
            result = json.loads(raw_result)
        except json.JSONDecodeError as exc:
            raise JDBrowserError("Playwright returned invalid product JSON") from exc
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise JDBrowserError("Playwright product result must contain items")
        return result


def build_jd_browser_registry(
    config: Optional[JDBrowserConfig] = None,
    runner: Optional[CLIRunner] = None,
    ant_planet_config: Optional[Any] = None,
    ant_planet_transport: Optional[Any] = None,
) -> ToolRegistry:
    from .jd_ant_planet import (
        AntPlanetJDConfig,
        AntPlanetJDTools,
        JDSearchWithBrowserFallback,
    )

    browser = JDBrowserTools(config or JDBrowserConfig.from_env(), runner=runner)
    resolved_ant_planet = ant_planet_config or AntPlanetJDConfig.from_env()
    ant_planet = AntPlanetJDTools(
        resolved_ant_planet,
        transport=ant_planet_transport,
    )
    tools = JDSearchWithBrowserFallback(ant_planet, browser)
    registry = ToolRegistry()
    register_commerce_tools(registry, tools, provider_label="京东商品源")
    if browser.config.history_db_path:
        monitor_tools = PriceMonitorTools(PriceMonitorStore(browser.config.history_db_path))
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


CATEGORY_DISCOUNTS = {
    "机械键盘": 0.15,
    "蓝牙耳机": 0.15,
    "手机": 0.12,
    "扫地机器人": 0.20,
    "咖啡机": 0.18,
    "other": 0.10,
}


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


def _search_code(keyword: str, page_size: int) -> str:
    keyword_json = json.dumps(keyword, ensure_ascii=False)
    search_url_json = json.dumps(
        "https://search.jd.com/Search?keyword=" + keyword,
        ensure_ascii=False,
    )
    return """async page => {
  const keyword = %s;
  const searchUrl = %s;
  const responsePromise = page.waitForResponse(
    response => response.url().includes('functionId=pc_search_searchWare') && response.status() === 200,
    { timeout: 12000 }
  ).catch(() => null);
  await page.goto(searchUrl, { waitUntil: 'domcontentloaded', timeout: 30000 });
  if (page.url().includes('passport.jd.com'))
    throw new Error('JD_LOGIN_REQUIRED');
  await page.waitForTimeout(1200);
  const initialBody = (await page.locator('body').innerText().catch(() => '')).slice(0, 800);
  if (initialBody.includes('登录') && initialBody.includes('手机扫码'))
    throw new Error('JD_LOGIN_REQUIRED');
  const boolish = value => {
    if (value === false || value === 0 || value === '0') return false;
    if (value === true || value === 1 || value === '1') return true;
    return null;
  };
  const response = await Promise.race([
    responsePromise,
    page.locator('li.gl-item, [data-sku].gl-item').first()
      .waitFor({ state: 'attached', timeout: 12000 }).then(() => null).catch(() => null),
  ]);
  let items = [];
  let totalCount = 0;
  if (response) {
    const payload = await response.json().catch(() => null);
    const wares = payload?.data?.wareList;
    if (payload?.code === 0 && Array.isArray(wares)) {
      items = wares.slice(0, %d).map(ware => ({
        sku_id: String(ware.skuId || ware.wareId || ware.productId || ''),
        title: ware.wareName || ware.shortName || '',
        current_price: ware.realPrice || ware.jdPrice || ware.jdPriceText || '',
        original_price: ware.oriPrice || '',
        shop_name: ware.shopName || '',
        comments: ware.comment || ware.commentFuzzy || '',
        average_score: ware.averageScore || '',
        self_support: Boolean(ware.selfSupport),
        stock_available: boolish(ware.stock),
        deliveryable: boolish(ware.deliveryable),
        rank_title: ware.rankInfo?.rankTitle || '',
        benefits: Array.isArray(ware.benefitList)
          ? ware.benefitList.map(item => item?.title || item?.content || item?.text || '').filter(Boolean)
          : [],
        image_url: ware.imageurl || '',
        category_id: String(ware.catid || ''),
      }));
      totalCount = payload.data.resultCount || items.length;
    }
  }
  if (!items.length) {
    await page.locator('li.gl-item, [data-sku].gl-item').first()
      .waitFor({ state: 'attached', timeout: 12000 }).catch(() => null);
    items = await page.locator('li.gl-item, [data-sku].gl-item').evaluateAll((nodes, limit) =>
      nodes.slice(0, limit).map(node => {
        const text = selector => (node.querySelector(selector)?.textContent || '').trim();
        const attr = (selector, name) => node.querySelector(selector)?.getAttribute(name) || '';
        const sku = node.getAttribute('data-sku') || node.querySelector('[data-sku]')?.getAttribute('data-sku') || '';
        const image = node.querySelector('.p-img img');
        const shop = text('.p-shop a') || text('.p-shop');
        return {
          sku_id: String(sku),
          title: text('.p-name em') || text('.p-name'),
          current_price: text('.p-price i') || text('.p-price'),
          original_price: '',
          shop_name: shop,
          comments: text('.p-commit a'),
          average_score: '',
          self_support: shop.includes('京东自营') || Boolean(node.querySelector('[class*=goods-icons]')),
          stock_available: null,
          deliveryable: null,
          rank_title: '',
          benefits: [...node.querySelectorAll('.p-icons i, .p-icons em')]
            .map(item => (item.textContent || '').trim()).filter(Boolean).slice(0, 8),
          image_url: image?.getAttribute('data-lazy-img') || image?.getAttribute('data-img') || image?.getAttribute('src') || '',
          category_id: attr('[data-catid]', 'data-catid'),
        };
      }), %d);
    totalCount = items.length;
  }
  if (!items.length) {
    const body = (await page.locator('body').innerText().catch(() => '')).slice(0, 500);
    if (body.includes('登录') && body.includes('手机扫码'))
      throw new Error('JD_LOGIN_REQUIRED');
    throw new Error('JD_SEARCH_EMPTY');
  }
  const deliveryRegion = await page.locator('.ui-areamini-text, [class*=delivery-address], [class*=address-text]').first()
    .innerText().catch(() => '');
  return {
    items,
    total_count: totalCount || items.length,
    observed_at: new Date().toISOString(),
    delivery_region: deliveryRegion.trim(),
  };
}""" % (keyword_json, search_url_json, page_size, page_size)


def _product_code(sku_id: str) -> str:
    product_url = json.dumps("https://item.jd.com/%s.html" % sku_id)
    sku_json = json.dumps(sku_id)
    return """async page => {
  await page.goto(%s, { waitUntil: 'domcontentloaded', timeout: 30000 });
  if (page.url().includes('passport.jd.com'))
    throw new Error('JD_LOGIN_REQUIRED');
  const titleLocator = page.locator('.sku-title-name, .sku-title-text').first();
  const priceLocator = page.locator('.product-price--value, .p-price .price').first();
  await titleLocator.waitFor({ state: 'visible', timeout: 20000 });
  await priceLocator.waitFor({ state: 'visible', timeout: 20000 });
  await page.waitForTimeout(800);
  const text = async locator => (await locator.count()) ? (await locator.first().innerText()).trim() : '';
  const title = await text(titleLocator);
  const currentPrice = await text(priceLocator);
  const originalPrice = await text(page.locator('.product-price--gray-line-through').first());
  let comments = await text(page.locator('.product-price-panel--options-comment-count').first());
  if (!comments || comments === '0') {
    const commentTitle = await text(page.locator('.comment-title').first());
    comments = commentTitle.match(/[（(]([^）)]+)[）)]/)?.[1] || comments;
  }
  const shopBlock = await text(page.locator('.top-shop-info').first());
  const shopName = shopBlock.split(/\\n/).map(value => value.trim()).filter(Boolean)[0] || '';
  const benefits = await page.locator('.service a, [class*=service] a').evaluateAll(
    links => [...new Set(links.map(link => link.textContent.trim()).filter(Boolean))].slice(0, 8)
  );
  const imageUrl = await page.locator('img[src*=s1440x1440], .spec-preview img, [class*=product-image] img').first()
    .getAttribute('src').catch(() => '');
  const addToCart = page.getByText('加入购物车', { exact: true }).first();
  const stockAvailable = await addToCart.count() ? await addToCart.isVisible() : null;
  const deliveryRegion = await text(page.locator('.ui-areamini-text, [class*=delivery-address], [class*=address-text]').first());
  return {
    items: [{
      sku_id: %s,
      title,
      current_price: currentPrice.replace(/[^0-9.]/g, ''),
      original_price: originalPrice.replace(/[^0-9.]/g, ''),
      shop_name: shopName,
      comments,
      average_score: '',
      self_support: shopName.includes('京东自营'),
      stock_available: stockAvailable,
      deliveryable: null,
      rank_title: '',
      benefits,
      image_url: imageUrl || '',
      category_id: '',
    }],
    total_count: 1,
    observed_at: new Date().toISOString(),
    delivery_region: deliveryRegion,
  };
}""" % (product_url, sku_json)


def _normalize_item(item: Dict[str, Any]) -> Dict[str, Any]:
    sku_id = str(item.get("sku_id") or "").strip()
    title = str(item.get("title") or "").strip()
    image_url = str(item.get("image_url") or "").strip()
    score = _decimal(item.get("average_score"))
    features = [
        label
        for label, terms in {
            "无线": ("无线", "蓝牙"),
            "降噪": ("降噪",),
            "静音": ("静音",),
            "办公": ("办公",),
            "游戏": ("游戏本", "游戏笔记本", "电竞本", "电竞", "RTX", "独显"),
            "浅色": ("白色", "浅色"),
        }.items()
        if any(term in title for term in terms)
    ]
    return {
        "sku_id": sku_id,
        "title": title or "未命名商品",
        "brand": item.get("shop_name"),
        "category": item.get("category_id") or None,
        "current_price_cents": _yuan_to_cents(item.get("current_price")),
        "original_price_cents": _yuan_to_cents(item.get("original_price")),
        "lowest_price_cents": None,
        "comment_score": min(max(float(score) / 5.0, 0.0), 1.0) if score is not None else 0.0,
        "comment_count": item.get("comments"),
        "features": features,
        "img_url": _absolute_image_url(image_url),
        "material_url": "https://item.jd.com/%s.html" % sku_id if sku_id else None,
        "commission_rate": None,
        "coupons": [],
        "is_self_operated": bool(item.get("self_support")),
        "shop_name": item.get("shop_name"),
        "stock_available": item.get("stock_available"),
        "deliveryable": item.get("deliveryable"),
        "rank_title": item.get("rank_title") or None,
        "benefits": [str(value) for value in item.get("benefits", []) if value],
    }


def _extract_sku(value: str) -> Optional[str]:
    url_match = re.search(
        r"(?:item\.jd\.com/(?:product/)?|item\.m\.jd\.com/product/)(\d{5,20})(?:\.html)?",
        value,
        re.IGNORECASE,
    )
    if url_match:
        return url_match.group(1)
    if re.fullmatch(r"\d{5,20}", value.strip()):
        return value.strip()
    label_match = re.search(r"\b(?:sku|商品编号|商品号)\s*[:：#]?\s*(\d{5,20})\b", value, re.IGNORECASE)
    return label_match.group(1) if label_match else None


RELEVANCE_RULES = {
    "游戏本": {
        "required": ("游戏本", "游戏笔记本", "电竞本"),
        "excluded": ("电脑包", "散热器", "散热支架", "键盘膜", "保护壳", "电源适配器", "贴膜"),
    },
    "机械键盘": {"required": ("键盘",), "excluded": ("键帽", "拔键器", "键盘膜", "轴体试轴器")},
    "蓝牙耳机": {"required": ("耳机",), "excluded": ("耳机套", "保护套", "充电仓保护", "耳机线")},
    "手机": {"required": ("手机", "iphone"), "excluded": ("手机壳", "保护膜", "数据线", "充电器", "支架")},
}

# 当用户关键词包含品牌级约束时，相邻品类商品不能作为替代品。这里保持确定性，
# 避免 LLM 在搜索后悄悄把“茅台酒”扩展成所有白酒。
STRICT_KEYWORD_TERMS = {
    "茅台": ("茅台",),
}


def _matches_keyword(title: str, keyword: str) -> bool:
    normalized = keyword.strip().lower()
    rule = RELEVANCE_RULES.get(normalized)
    if not rule:
        lowered = title.lower()
        required = next(
            (terms for marker, terms in STRICT_KEYWORD_TERMS.items() if marker in normalized),
            (),
        )
        return not required or all(term in lowered for term in required)
    lowered = title.lower()
    return any(term in lowered for term in rule["required"]) and not any(
        term in lowered for term in rule["excluded"]
    )


def _default_cli_path() -> str:
    project_cli = Path(__file__).resolve().parents[2] / "node_modules" / ".bin" / "playwright-cli"
    if project_cli.exists():
        return str(project_cli)
    return shutil.which("playwright-cli") or "playwright-cli"


def _default_cli_runner(command: Sequence[str], timeout_seconds: float) -> Dict[str, Any]:
    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError as exc:
        raise JDBrowserError(
            "playwright-cli is not installed; run npm install",
            code="CLI_NOT_INSTALLED",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise JDBrowserError(
            "the isolated JD browser timed out; retry later or refresh its login state",
            code="BROWSER_TIMEOUT",
        ) from exc
    stdout = completed.stdout.strip()
    if completed.returncode != 0:
        message = completed.stderr.strip() or stdout or "Playwright CLI failed"
        lowered = message.lower()
        if "jd_login_required" in lowered:
            code = "JD_LOGIN_REQUIRED"
        elif "timeouterror" in lowered or "timeout" in lowered:
            code = "JD_RESPONSE_TIMEOUT"
        elif any(token in lowered for token in ("target page", "browser has been closed", "not connected", "session closed")):
            code = "BROWSER_SESSION_LOST"
        elif "403" in lowered or "访问频繁" in message:
            code = "JD_RATE_LIMITED"
        else:
            code = "PLAYWRIGHT_COMMAND_FAILED"
        raise JDBrowserError(message[:500], code=code)
    try:
        value = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise JDBrowserError("Playwright CLI returned non-JSON output", code="INVALID_CLI_OUTPUT") from exc
    if not isinstance(value, dict):
        raise JDBrowserError("Playwright CLI returned an invalid result", code="INVALID_CLI_OUTPUT")
    if value.get("isError"):
        message = str(value.get("error") or "Playwright command failed")[:500]
        lowered = message.lower()
        if "jd_login_required" in lowered:
            code = "JD_LOGIN_REQUIRED"
        elif "timeouterror" in lowered or "timeout" in lowered:
            code = "JD_RESPONSE_TIMEOUT"
        elif any(token in lowered for token in ("target page", "browser has been closed", "not connected", "session closed")):
            code = "BROWSER_SESSION_LOST"
        elif "403" in lowered or "访问频繁" in message:
            code = "JD_RATE_LIMITED"
        else:
            code = "PLAYWRIGHT_COMMAND_FAILED"
        raise JDBrowserError(message, code=code)
    return value


def _decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _yuan_to_cents(value: Any) -> Optional[int]:
    amount = _decimal(value)
    if amount is None:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _absolute_image_url(value: str) -> Optional[str]:
    if not value:
        return None
    if value.startswith("//"):
        return "https:" + value
    if value.startswith("https://"):
        return value
    return "https://img14.360buyimg.com/n1/" + value.lstrip("/")
