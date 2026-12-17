from __future__ import annotations

import asyncio
import base64
import html
import json
import os
import re
import time
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from ..commerce import register_commerce_tools, register_legacy_selected_goods
from ..concurrency import async_thread_lock
from ..price_history import PriceHistoryStore
from ..product_cache import DEFAULT_CACHE_DB, ProductCache
from ..price_monitor import PriceMonitorStore, PriceMonitorTools
from ..registry import ToolRegistry, ToolSpec


EBAY_SCOPE = "https://api.ebay.com/oauth/api_scope"
MARKETPLACE_CURRENCIES = {
    "EBAY_AT": "EUR", "EBAY_AU": "AUD", "EBAY_BE": "EUR", "EBAY_CA": "CAD",
    "EBAY_CH": "CHF", "EBAY_DE": "EUR", "EBAY_ES": "EUR", "EBAY_FR": "EUR",
    "EBAY_GB": "GBP", "EBAY_HK": "HKD", "EBAY_IE": "EUR", "EBAY_IT": "EUR",
    "EBAY_NL": "EUR", "EBAY_PL": "PLN", "EBAY_SG": "SGD", "EBAY_US": "USD",
}

EbayTransport = Callable[
    [str, str, Dict[str, str], Optional[bytes], float],
    Tuple[Dict[str, Any], Dict[str, str]],
]


class EbayBrowseError(RuntimeError):
    def __init__(self, message: str, code: Optional[str] = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class EbayBrowseConfig:
    client_id: str
    client_secret: str
    environment: str = "production"
    marketplace_id: str = "EBAY_US"
    timeout_seconds: float = 20.0
    cache_ttl_seconds: int = 300
    affiliate_campaign_id: Optional[str] = None
    affiliate_reference_id: Optional[str] = None
    delivery_country: Optional[str] = None
    delivery_postal_code: Optional[str] = None
    history_db_path: Optional[str] = None
    api_base_url: Optional[str] = None
    cache_db_path: Optional[str] = None

    def __post_init__(self) -> None:
        environment = self.environment.lower()
        if environment not in {"sandbox", "production"}:
            raise ValueError("EBAY_ENVIRONMENT must be sandbox or production")
        if not self.client_id or not self.client_secret:
            raise ValueError("eBay Client ID and Client Secret are required")
        if self.marketplace_id not in MARKETPLACE_CURRENCIES:
            raise ValueError("unsupported EBAY_MARKETPLACE_ID: %s" % self.marketplace_id)
        if self.timeout_seconds <= 0:
            raise ValueError("EBAY_TIMEOUT_SECONDS must be greater than zero")
        if self.cache_ttl_seconds < 0:
            raise ValueError("EBAY_CACHE_TTL_SECONDS cannot be negative")
        if self.api_base_url and not self.api_base_url.startswith("https://"):
            raise ValueError("EBAY_API_BASE_URL must use HTTPS")

    @property
    def base_url(self) -> str:
        if self.api_base_url:
            return self.api_base_url.rstrip("/")
        host = "api.sandbox.ebay.com" if self.environment.lower() == "sandbox" else "api.ebay.com"
        return "https://%s" % host

    @property
    def currency(self) -> str:
        return MARKETPLACE_CURRENCIES[self.marketplace_id]

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "EbayBrowseConfig":
        env = os.environ if environ is None else environ
        environment = env.get("EBAY_ENVIRONMENT", "production").strip().lower()
        prefix = "EBAY_SANDBOX_" if environment == "sandbox" else "EBAY_PRODUCTION_"
        default_history = Path(__file__).resolve().parents[2] / ".evipick" / "price_history.sqlite3"
        return cls(
            client_id=(env.get(prefix + "CLIENT_ID") or env.get("EBAY_CLIENT_ID", "")).strip(),
            client_secret=(env.get(prefix + "CLIENT_SECRET") or env.get("EBAY_CLIENT_SECRET", "")).strip(),
            environment=environment,
            marketplace_id=env.get("EBAY_MARKETPLACE_ID", "EBAY_US").strip().upper(),
            timeout_seconds=float(env.get("EBAY_TIMEOUT_SECONDS", "20")),
            cache_ttl_seconds=int(env.get("EBAY_CACHE_TTL_SECONDS", "300")),
            affiliate_campaign_id=env.get("EBAY_AFFILIATE_CAMPAIGN_ID", "").strip() or None,
            affiliate_reference_id=env.get("EBAY_AFFILIATE_REFERENCE_ID", "").strip() or None,
            delivery_country=env.get("EBAY_DELIVERY_COUNTRY", "").strip().upper() or None,
            delivery_postal_code=env.get("EBAY_DELIVERY_POSTAL_CODE", "").strip() or None,
            history_db_path=env.get("EVIPICK_PRICE_HISTORY_DB", str(default_history)).strip() or None,
            api_base_url=env.get("EBAY_API_BASE_URL", "").strip() or None,
            cache_db_path=env.get("EVIPICK_PRODUCT_CACHE_DB", DEFAULT_CACHE_DB).strip() or None,
        )


class EbayBrowseClient:
    def __init__(
        self,
        config: EbayBrowseConfig,
        transport: Optional[EbayTransport] = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.transport = transport or _default_transport
        self.monotonic = monotonic
        self._access_token: Optional[str] = None
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()

    async def access_token(self) -> str:
        if self._access_token and self.monotonic() < self._token_expires_at:
            return self._access_token
        async with async_thread_lock(self._token_lock):
            if self._access_token and self.monotonic() < self._token_expires_at:
                return self._access_token
            credentials = base64.b64encode(
                (self.config.client_id + ":" + self.config.client_secret).encode("utf-8")
            ).decode("ascii")
            body = urlencode({"grant_type": "client_credentials", "scope": EBAY_SCOPE}).encode("utf-8")
            payload, _ = await self._request(
                "POST",
                self.config.base_url + "/identity/v1/oauth2/token",
                {
                    "Authorization": "Basic " + credentials,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                body,
            )
            token = payload.get("access_token")
            if not isinstance(token, str) or not token:
                raise EbayBrowseError("eBay OAuth response did not contain an access token", "EBAY_OAUTH_INVALID_RESPONSE")
            expires_in = payload.get("expires_in", 7200)
            lifetime = int(expires_in) if isinstance(expires_in, (int, float)) else 7200
            self._access_token = token
            self._token_expires_at = self.monotonic() + max(1, lifetime - 60)
            return token

    async def get(self, path: str, params: Mapping[str, Any]) -> Dict[str, Any]:
        token = await self.access_token()
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "X-EBAY-C-MARKETPLACE-ID": self.config.marketplace_id,
        }
        end_user_context = self._end_user_context()
        if end_user_context:
            headers["X-EBAY-C-ENDUSERCTX"] = end_user_context
        url = self.config.base_url + path
        query = urlencode([(key, str(value)) for key, value in params.items() if value is not None])
        if query:
            url += "?" + query
        payload, _ = await self._request("GET", url, headers, None)
        return payload

    def _end_user_context(self) -> str:
        parts = []
        if self.config.affiliate_campaign_id:
            parts.append("affiliateCampaignId=" + self.config.affiliate_campaign_id)
            if self.config.affiliate_reference_id:
                parts.append("affiliateReferenceId=" + self.config.affiliate_reference_id)
        if self.config.delivery_country:
            location = "country=%s" % self.config.delivery_country
            if self.config.delivery_postal_code:
                location += ",zip=" + self.config.delivery_postal_code
            parts.append("contextualLocation=" + quote(location, safe=""))
        return ",".join(parts)

    async def _request(
        self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes]
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        try:
            return await asyncio.to_thread(
                self.transport, method, url, headers, body, self.config.timeout_seconds
            )
        except HTTPError as exc:
            code = "EBAY_RATE_LIMITED" if exc.code == 429 else "EBAY_HTTP_ERROR"
            if exc.code in {401, 403}:
                code = "EBAY_AUTH_FAILED"
            raise EbayBrowseError(
                "eBay API request failed with HTTP %d" % exc.code,
                code,
                retryable=exc.code == 429 or exc.code >= 500,
            ) from exc
        except (URLError, TimeoutError) as exc:
            raise EbayBrowseError("eBay API network request failed", "EBAY_UNAVAILABLE", retryable=True) from exc


class EbayCommerceAdapter:
    DETAIL_FETCH_LIMIT = 20
    DETAIL_FETCH_CONCURRENCY = 5

    def __init__(self, client: EbayBrowseClient, config: EbayBrowseConfig) -> None:
        self.client = client
        self.config = config
        self._price_cache: Dict[str, Dict[str, Any]] = {}
        self._details_cache: Dict[str, Dict[str, Any]] = {}
        self._search_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._history = PriceHistoryStore(config.history_db_path) if config.history_db_path else None
        self.history_store = self._history
        try:
            self._product_cache = ProductCache(config.cache_db_path) if config.cache_db_path else None
        except Exception:  # noqa: BLE001 - 缓存初始化失败不阻断商品查询
            self._product_cache = None

    async def search(
        self,
        keyword: str,
        price_min: Optional[int] = None,
        price_max: Optional[int] = None,
        sort_by: str = "comment_score",
        page_size: int = 20,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        limit = min(max(int(page_size), 1), 200)
        cache_key = json.dumps(
            [keyword, price_min, price_max, sort_by, limit, self.config.marketplace_id],
            ensure_ascii=False,
        )
        cached = self._search_cache.get(cache_key)
        if cached and self.client.monotonic() - cached[0] <= self.config.cache_ttl_seconds:
            return cached[1]
        params: Dict[str, Any] = {"q": keyword, "limit": limit}
        filters = _price_filters(price_min, price_max, self.config.currency)
        if filters:
            params["filter"] = filters
        sort = {"price_asc": "price", "price_desc": "-price", "newly_listed": "newlyListed"}.get(sort_by)
        if sort:
            params["sort"] = sort
        payload = await self.client.get("/buy/browse/v1/item_summary/search", params)
        raw_items = payload.get("itemSummaries", [])
        items = [
            normalized
            for normalized in (_normalize_item(item, self.config.currency) for item in raw_items)
            if normalized is not None
        ]
        for item in items:
            item["marketplace_id"] = self.config.marketplace_id
            item["price_scope"] = "listing_price_excludes_shipping_and_checkout_adjustments"
            self._price_cache[item["sku_id"]] = _price_from_item(item)
        self._record_history(items)
        result = {
            "items": items,
            "source": "ebay_browse_api",
            "provider": "eBay",
            "price_source": "ebay_browse_api",
            "price_scope": "listing_price_excludes_shipping_and_checkout_adjustments",
            "marketplace_id": self.config.marketplace_id,
            "currency": self.config.currency,
            "total_count": payload.get("total", len(items)),
            "observed_at": _observed_at(items),
            "warning": "listing_price_may_exclude_shipping_tax_and_checkout_adjustments",
        }
        self._search_cache[cache_key] = (self.client.monotonic(), result)
        return result

    async def lookup_offer(self, sku_id: str) -> Dict[str, Any]:
        raw = await self.client.get("/buy/browse/v1/item/" + quote(sku_id, safe=""), {})
        item = _normalize_item(raw, self.config.currency)
        if item is None or item["sku_id"] != sku_id:
            raise EbayBrowseError("eBay listing is unavailable", "EBAY_LISTING_UNAVAILABLE")
        item.update(platform="ebay", marketplace_id=self.config.marketplace_id,
                    price_scope="listing_price_excludes_shipping_and_checkout_adjustments")
        self._price_cache[sku_id] = _price_from_item(item)
        self._details_cache[sku_id] = _detail_record(item)
        if self._product_cache is not None:
            try:
                self._product_cache.set_details(sku_id, self._details_cache[sku_id])
            except Exception:  # noqa: BLE001 - 缓存写入失败不影响本次查询
                pass
        self._record_history([item])
        return item

    async def offer_details(self, sku_ids: List[str], _idempotency_key: str = "") -> Dict[str, Any]:
        requested = [str(item_id) for item_id in sku_ids[:100]]
        detail_errors: Dict[str, str] = {}
        pending = [sku_id for sku_id in requested if sku_id not in self._details_cache]
        if pending and self._product_cache is not None:
            still_pending = []
            for sku_id in pending:
                cached_detail = self._product_cache.get_details(sku_id)
                if cached_detail is not None:
                    self._details_cache[sku_id] = cached_detail
                else:
                    still_pending.append(sku_id)
            pending = still_pending
        pending = pending[: self.DETAIL_FETCH_LIMIT]
        if pending:
            semaphore = asyncio.Semaphore(self.DETAIL_FETCH_CONCURRENCY)

            async def fetch(sku_id: str) -> None:
                async with semaphore:
                    try:
                        await self.lookup_offer(sku_id)
                    except Exception as exc:  # noqa: BLE001 - 详情补充失败不阻断已有报价证据
                        detail_errors[sku_id] = str(getattr(exc, "code", None) or exc)

            await asyncio.gather(*(fetch(sku_id) for sku_id in pending))
        prices = {
            sku_id: self._price_cache[sku_id]
            for sku_id in requested
            if sku_id in self._price_cache
        }
        details = {
            sku_id: self._details_cache[sku_id]
            for sku_id in requested
            if sku_id in self._details_cache
        }
        warning = None
        if len(prices) != len(requested):
            warning = "some_items_not_in_search_cache"
        elif len(details) != len(requested):
            warning = "some_item_details_unavailable"
        result = {
            "prices": prices,
            "details": details,
            "source": "ebay_browse_api",
            "price_source": "ebay_browse_api",
            "price_scope": "listing_price_excludes_shipping_and_checkout_adjustments",
            "currency": self.config.currency,
            "warning": warning,
        }
        if detail_errors:
            result["detail_errors"] = detail_errors
        return result

    async def price_info(
        self, sku_ids: List[str], _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.offer_details(sku_ids, _idempotency_key=_idempotency_key)

    async def selected_goods(self, page_size: int = 20, _idempotency_key: str = "", **kwargs: Any) -> Dict[str, Any]:
        keyword = str(kwargs.get("keyword") or "best selling")
        return await self.search(keyword, page_size=page_size, _idempotency_key=_idempotency_key)

    async def timing_unavailable(self, _idempotency_key: str = "", **kwargs: Any) -> Dict[str, Any]:
        raise EbayBrowseError("eBay adapter does not yet have enough price history", "EBAY_HISTORY_UNAVAILABLE")

    async def price_history(self, **kwargs: Any) -> Dict[str, Any]:
        return await self.timing_unavailable(**kwargs)

    def health(self) -> Dict[str, Any]:
        return {
            "ebay": {
                "status": "configured",
                "environment": self.config.environment,
                "marketplace_id": self.config.marketplace_id,
                "currency": self.config.currency,
            }
        }

    def _record_history(self, items: List[Dict[str, Any]]) -> None:
        if not self._history or not items:
            return
        self._history.record_items(items, _observed_at(items), source="ebay_browse_api", marketplace_id=self.config.marketplace_id)
        summaries = self._history.summaries(
            {
                item["sku_id"]: item["current_price_cents"]
                for item in items
                if isinstance(item.get("current_price_cents"), int)
            },
            source="ebay_browse_api", currency=self.config.currency, platform="ebay", marketplace_id=self.config.marketplace_id,
            price_scope="listing_price_excludes_shipping_and_checkout_adjustments",
        )
        for item_id, summary in summaries.items():
            self._price_cache.setdefault(item_id, {}).update(summary)


def build_ebay_registry(
    config: Optional[EbayBrowseConfig] = None,
    transport: Optional[EbayTransport] = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> ToolRegistry:
    resolved = config or EbayBrowseConfig.from_env()
    tools = EbayCommerceAdapter(
        EbayBrowseClient(resolved, transport=transport, monotonic=monotonic), resolved
    )
    registry = ToolRegistry()
    register_commerce_tools(registry, tools, provider_label="eBay Browse API")
    register_legacy_selected_goods(registry, tools.selected_goods, "搜索 eBay 热门候选商品")
    if resolved.history_db_path:
        monitor_tools = PriceMonitorTools(PriceMonitorStore(resolved.history_db_path))
        registry.register(ToolSpec("price_monitor_create", "持久化 eBay 商品降价监控任务", monitor_tools.create, ["sku_id", "title", "target_price_cents", "current_price_cents"], "WRITE"))
    return registry


# 为实例化旧类名的集成保留导入兼容性。
EbayBrowseTools = EbayCommerceAdapter


def _price_filters(price_min: Optional[int], price_max: Optional[int], currency: str) -> str:
    if price_min is None and price_max is None:
        return ""
    low = _decimal_text(price_min) if price_min is not None else ""
    high = _decimal_text(price_max) if price_max is not None else ""
    return "price:[%s..%s],priceCurrency:%s" % (low, high, currency)


def _normalize_aspects(raw: Dict[str, Any]) -> Dict[str, str]:
    """提取 eBay 结构化商品规格（localizedAspects / product.aspects）为 name -> value。"""
    aspects: Dict[str, str] = {}
    product = raw.get("product") if isinstance(raw.get("product"), dict) else {}
    sources = [raw.get("localizedAspects"), product.get("aspects")]
    for source in sources:
        if not isinstance(source, list):
            continue
        for entry in source:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            value = str(entry.get("value") or "").strip()
            if name and value:
                aspects.setdefault(name, value)
    return aspects


_MAX_DESCRIPTION_CHARS = 500
_MAX_ADDITIONAL_IMAGES = 4
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean_description(value: Any, limit: int = _MAX_DESCRIPTION_CHARS) -> str:
    """去 HTML 标签/脚本、反转义、压缩空白并截断，得到可送 LLM 的卖家描述纯文本。"""
    text = str(value or "")
    if not text:
        return ""
    text = _SCRIPT_STYLE_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = " ".join(text.split())
    return text[:limit]


def _additional_image_urls(raw: Any) -> List[str]:
    entries = raw.get("additionalImages") if isinstance(raw.get("additionalImages"), list) else []
    urls: List[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("imageUrl") or "").strip()
        if url and url not in urls:
            urls.append(url)
        if len(urls) >= _MAX_ADDITIONAL_IMAGES:
            break
    return urls


def _normalize_item(raw: Any, fallback_currency: str) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    item_id = raw.get("itemId")
    title = raw.get("title")
    price = raw.get("price") if isinstance(raw.get("price"), dict) else {}
    current = _money_cents(price.get("value"))
    if not item_id or not title or current is None:
        return None
    currency = str(price.get("currency") or fallback_currency).upper()
    marketing = raw.get("marketingPrice") if isinstance(raw.get("marketingPrice"), dict) else {}
    original_raw = marketing.get("originalPrice") if isinstance(marketing.get("originalPrice"), dict) else {}
    seller = raw.get("seller") if isinstance(raw.get("seller"), dict) else {}
    categories = raw.get("categories") if isinstance(raw.get("categories"), list) else []
    image = raw.get("image") if isinstance(raw.get("image"), dict) else {}
    shipping = raw.get("shippingOptions") if isinstance(raw.get("shippingOptions"), list) else []
    shipping_cost = None
    shipping_currency = None
    if shipping and isinstance(shipping[0], dict):
        cost = shipping[0].get("shippingCost")
        if isinstance(cost, dict):
            shipping_cost = _money_cents(cost.get("value"))
            shipping_currency = str(cost["currency"]).upper() if cost.get("currency") else None
    observed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    item_url = raw.get("itemAffiliateWebUrl") or raw.get("itemWebUrl")
    aspects = _normalize_aspects(raw)
    brand = raw.get("brand") or aspects.get("Brand") or aspects.get("Brand Name")
    color = raw.get("color") or aspects.get("Color")
    return {
        "sku_id": str(item_id),
        "title": str(title),
        "brand": str(brand) if brand else None,
        "color": str(color) if color else None,
        "aspects": aspects,
        "category": str(categories[0].get("categoryName", "")) if categories and isinstance(categories[0], dict) else "",
        "current_price_cents": current,
        "original_price_cents": (_money_cents(original_raw.get("value"))
                                 if str(original_raw.get("currency", "")).upper() == currency else None),
        "currency": currency,
        "condition": raw.get("condition"),
        "shop_name": seller.get("username"),
        "seller_feedback_percentage": seller.get("feedbackPercentage"),
        "seller_feedback_score": seller.get("feedbackScore"),
        "buying_options": raw.get("buyingOptions", []),
        "shipping_cost_cents": shipping_cost,
        "shipping_currency": shipping_currency,
        "stock_available": None,
        "deliveryable": None,
        "platform": "ebay",
        "material_url": item_url,
        "source_url": item_url,
        "img_url": image.get("imageUrl"),
        "additional_images": _additional_image_urls(raw),
        "description": _clean_description(raw.get("description")),
        "observed_at": observed,
        "price_source": "ebay_browse_api",
        "features": [],
    }


def _price_from_item(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: item.get(key)
        for key in (
            "current_price_cents", "original_price_cents", "currency", "shipping_cost_cents", "shipping_currency",
            "source_url", "observed_at", "price_source",
        )
    }


def _detail_record(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "title": item.get("title"),
        "brand": item.get("brand"),
        "color": item.get("color"),
        "condition": item.get("condition"),
        "aspects": item.get("aspects") or {},
        "img_url": item.get("img_url"),
        "additional_images": item.get("additional_images") or [],
        "description": item.get("description") or "",
    }


def _money_cents(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None


def _decimal_text(cents: int) -> str:
    return format(Decimal(cents) / Decimal(100), ".2f")


def _observed_at(items: List[Dict[str, Any]]) -> Optional[str]:
    return next((str(item["observed_at"]) for item in items if item.get("observed_at")), None)


def _default_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: Optional[bytes],
    timeout_seconds: float,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    request = Request(url, data=body, headers=headers, method=method)
    with urlopen(request, timeout=timeout_seconds) as response:
        payload = json.loads(response.read().decode("utf-8"))
        response_headers = dict(response.headers.items())
    if not isinstance(payload, dict):
        raise EbayBrowseError("eBay API returned non-object JSON", "EBAY_INVALID_RESPONSE")
    return payload, response_headers
