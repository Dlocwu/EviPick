from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..commerce import register_commerce_tools, register_legacy_selected_goods
from ..registry import ToolRegistry, ToolSpec
from ..observability import compact, logger
from ..price_history import PriceHistoryStore
from ..price_monitor import PriceMonitorStore, PriceMonitorTools

JDTransport = Callable[[str, Dict[str, str], Dict[str, str], float], Dict[str, Any]]


class JDUnionError(RuntimeError):
    def __init__(self, message: str, code: Optional[str] = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class JDUnionConfig:
    app_key: str
    secret_key: str
    site_id: str
    endpoint: str = "https://api.jd.com/routerjson"
    timeout_seconds: float = 15.0
    elite_id: int = 22
    history_db_path: Optional[str] = None
    access_token: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.app_key or not self.secret_key:
            raise ValueError("JD_UNION_APP_KEY and JD_UNION_SECRET_KEY are required")
        if not self.site_id:
            raise ValueError("JD_UNION_SITE_ID is required for promotion links")
        if not self.endpoint.startswith("https://"):
            raise ValueError("JD Union endpoint must use HTTPS")

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "JDUnionConfig":
        env = os.environ if environ is None else environ
        default_history = Path(__file__).resolve().parents[2] / ".evipick" / "price_history.sqlite3"
        return cls(
            app_key=env.get("JD_UNION_APP_KEY", "").strip(),
            secret_key=env.get("JD_UNION_SECRET_KEY", env.get("JD_UNION_APP_SECRET", "")).strip(),
            site_id=env.get("JD_UNION_SITE_ID", "").strip(),
            endpoint=env.get("JD_UNION_ENDPOINT", "https://api.jd.com/routerjson").strip(),
            timeout_seconds=float(env.get("JD_UNION_TIMEOUT_SECONDS", "15")),
            elite_id=int(env.get("JD_UNION_ELITE_ID", "22")),
            history_db_path=env.get("EVIPICK_PRICE_HISTORY_DB", str(default_history)).strip() or None,
            access_token=env.get("JD_UNION_ACCESS_TOKEN", "").strip() or None,
        )


class JDUnionClient:
    """轻量且无依赖的 JOS 客户端；密钥不会离开签名边界。"""

    def __init__(
        self,
        config: JDUnionConfig,
        transport: Optional[JDTransport] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.config = config
        self.transport = transport or _default_transport
        self.clock = clock or datetime.now

    def build_request(self, method: str, params: Dict[str, Any]) -> Dict[str, str]:
        request_params = {
            "method": method,
            "app_key": self.config.app_key,
            "timestamp": self.clock().strftime("%Y-%m-%d %H:%M:%S"),
            "format": "json",
            "v": "1.0",
            "sign_method": "md5",
            "360buy_param_json": json.dumps(
                params, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            ),
        }
        if self.config.access_token:
            request_params["access_token"] = self.config.access_token
        request_params["sign"] = sign_request(request_params, self.config.secret_key)
        return request_params

    async def execute(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        form = self.build_request(method, params)
        log = logger("jd")
        started = time.monotonic()
        log.info("api.request method=%s params=%s", method, compact(params))
        try:
            payload = await asyncio.to_thread(
                self.transport,
                self.config.endpoint,
                {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
                form,
                self.config.timeout_seconds,
            )
        except HTTPError as exc:
            log.warning("api.response method=%s status=http_error code=%d", method, exc.code)
            raise JDUnionError("JD Union HTTP %d" % exc.code, retryable=exc.code == 429 or exc.code >= 500) from exc
        except (URLError, TimeoutError) as exc:
            log.warning("api.response method=%s status=network_error", method)
            raise JDUnionError("JD Union network request failed", retryable=True) from exc
        try:
            result = _unwrap_response(method, payload)
        except Exception as exc:
            log.warning(
                "api.response method=%s status=business_error elapsed_ms=%d error=%s",
                method,
                int((time.monotonic() - started) * 1000),
                str(exc)[:240],
            )
            raise
        log.info(
            "api.response method=%s status=ok elapsed_ms=%d request_id=%s",
            method,
            int((time.monotonic() - started) * 1000),
            result.get("requestId") or "-",
        )
        return result


class JDUnionTools:
    def __init__(
        self,
        client: JDUnionClient,
        site_id: str,
        elite_id: int = 22,
        history_db_path: Optional[str] = None,
    ) -> None:
        self.client = client
        self.site_id = site_id
        self.elite_id = elite_id
        self._price_cache: Dict[str, Dict[str, Any]] = {}
        self._history = PriceHistoryStore(history_db_path) if history_db_path else None
        self.history_store = self._history
        self._recommend_enabled = True

    async def search(
        self,
        keyword: str,
        price_min: Optional[int] = None,
        price_max: Optional[int] = None,
        sort_by: str = "comment_score",
        page_size: int = 20,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        # 有意不调用 goods.query，因为许多账号没有此权限。Rank 和京粉接口会提供
        # 已授权的候选集合，再根据用户的语义关键词在本地筛选。
        requested_sku = str(keyword).strip() if str(keyword).strip().isdigit() else None
        if requested_sku:
            result = await self.client.execute(
                "jd.union.open.goods.promotiongoodsinfo.query", {"skuIds": requested_sku}
            )
            raw_items = _flatten_goods_data(result.get("data", []))
            request_ids = [str(result["requestId"])] if result.get("requestId") else []
            warnings: List[str] = []
        else:
            raw_items, request_ids, warnings = await self._authorized_catalog(keyword)
        raw_items = _filter_raw_goods(raw_items, keyword, price_min, price_max)
        items = self._normalize_and_cache(raw_items)
        self._record_history(items)
        return {
            "items": items[: min(max(page_size, 1), 30)],
            "source": "jd_union_authorized_catalog",
            "request_ids": request_ids,
            "total_count": len(items),
            "warning": ",".join(warnings) if warnings else None,
        }

    async def offer_details(
        self, sku_ids: List[str], _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        numeric_ids = [_numeric_sku(value) for value in sku_ids[:100]]
        if not numeric_ids:
            return {"prices": {}, "source": "jd_union_catalog", "request_ids": []}
        prices = {
            str(sku_id): self._price_cache[str(sku_id)]
            for sku_id in numeric_ids
            if str(sku_id) in self._price_cache
        }
        missing = [sku_id for sku_id in numeric_ids if str(sku_id) not in prices]
        request_ids: List[str] = []
        if missing:
            result = await self.client.execute(
                "jd.union.open.goods.promotiongoodsinfo.query",
                {"skuIds": ",".join(str(sku_id) for sku_id in missing)},
            )
            if result.get("requestId"):
                request_ids.append(str(result["requestId"]))
            for item in result.get("data", []):
                sku_id = _raw_sku_id(item)
                if sku_id:
                    prices[sku_id] = _normalize_price(item)
            normalized = self._normalize_and_cache(_flatten_goods_data(result.get("data", [])))
            self._record_history(normalized)
        return {
            "prices": prices,
            "source": "jd_union_catalog",
            "request_ids": request_ids,
            "warning": "catalog_price_evidence" if not missing else None,
        }

    async def price_info(
        self, sku_ids: List[str], _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.offer_details(sku_ids, _idempotency_key=_idempotency_key)

    async def selected_goods(
        self,
        category_id: Optional[str] = None,
        price_min: Optional[int] = None,
        price_max: Optional[int] = None,
        commission_rate_min: Optional[float] = None,
        page_size: int = 20,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        request: Dict[str, Any] = {
            "eliteId": self.elite_id,
            "pageIndex": 1,
            "pageSize": min(max(page_size, 1), 50),
            "sort": "desc",
        }
        result = await self.client.execute("jd.union.open.goods.jingfen.query", {"goodsReq": request})
        items = self._normalize_and_cache(result.get("data", []))
        items = _filter_selected(items, price_min, price_max, commission_rate_min)
        return {"items": items, "source": "jd_union", "request_id": result.get("requestId")}

    async def promo_link(
        self,
        sku_id: str,
        position_id: Optional[str] = None,
        coupon_url: Optional[str] = None,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        request: Dict[str, Any] = {
            "materialId": "https://item.jd.com/%s.html" % _numeric_sku(sku_id),
            "siteId": self.site_id,
        }
        if position_id:
            request["positionId"] = position_id
        if coupon_url:
            request["couponUrl"] = coupon_url
        result = await self.client.execute(
            "jd.union.open.mcp.promotion.get", {"promotionCodeReq": request}
        )
        data = result.get("data") or {}
        if isinstance(data, list):
            data = data[0] if data and isinstance(data[0], dict) else {}
        click_url = data.get("clickURL") or data.get("clickUrl")
        if not click_url:
            raise JDUnionError("JD Union promotion response did not contain clickURL")
        return {
            "short_url": click_url,
            "click_url": click_url,
            "j_command": data.get("jCommand"),
            "commission_rate": None,
            "source": "jd_union",
            "request_id": result.get("requestId"),
        }

    async def timing_unavailable(self, _idempotency_key: str = "", **kwargs: Any) -> Dict[str, Any]:
        raise JDUnionError("180-day price history is not available from the JD Union adapter")

    async def price_history(self, **kwargs: Any) -> Dict[str, Any]:
        return await self.timing_unavailable(**kwargs)

    async def _authorized_catalog(
        self, keyword: str
    ) -> tuple[List[Dict[str, Any]], List[str], List[str]]:
        rank_id = _rank_id_for_keyword(keyword)
        elite_id = _elite_id_for_keyword(keyword, self.elite_id)
        calls = []
        if self._recommend_enabled:
            calls.extend(
                ("recommend", self.client.execute(
                    "jd.union.open.goods.recommend.query",
                    {
                        "goodsReq": {
                            "keyword": keyword,
                            "pageIndex": page_index,
                            "pageSize": 20,
                        }
                    },
                ))
                for page_index in range(1, 3)
            )
        calls.extend(
            ("rank", self.client.execute(
                "jd.union.open.goods.rank.query",
                {
                    "RankGoodsReq": {
                        "rankId": rank_id,
                        "sortType": 3,
                        "pageIndex": page_index,
                        "pageSize": 20,
                    }
                },
            ))
            for page_index in range(1, 4)
        )
        calls.extend(
            ("jingfen", self.client.execute(
                "jd.union.open.goods.jingfen.query",
                {
                    "goodsReq": {
                        "eliteId": elite_id,
                        "pageIndex": page_index,
                        "pageSize": 50,
                        "sort": "desc",
                    }
                },
            ))
            for page_index in range(1, 4)
        )
        results = await asyncio.gather(
            *(call for _, call in calls), return_exceptions=True
        )
        items: List[Dict[str, Any]] = []
        request_ids: List[str] = []
        warnings: List[str] = []
        successful_sources = 0
        for (source, _), result in zip(calls, results):
            if isinstance(result, Exception):
                if source == "recommend" and isinstance(result, JDUnionError) and _permission_denied(result):
                    self._recommend_enabled = False
                warning = "%s_unavailable" % source
                if warning not in warnings:
                    warnings.append(warning)
                continue
            successful_sources += 1
            if result.get("requestId"):
                request_ids.append(str(result["requestId"]))
            items.extend(_flatten_goods_data(result.get("data", [])))
        if not successful_sources:
            first_error = next(result for result in results if isinstance(result, Exception))
            raise first_error
        return items, request_ids, warnings

    def _record_history(self, items: List[Dict[str, Any]]) -> None:
        if not self._history or not items:
            return
        observed_at = next(
            (
                self._price_cache[item["sku_id"]].get("observed_at")
                for item in items
                if item.get("sku_id") in self._price_cache
            ),
            None,
        )
        self._history.record_items(items, observed_at, source="jd_union")
        summaries = self._history.summaries(
            {
                item["sku_id"]: item["current_price_cents"]
                for item in items
                if item.get("sku_id") and isinstance(item.get("current_price_cents"), int)
            }
        )
        for sku_id, summary in summaries.items():
            self._price_cache.setdefault(sku_id, {}).update(summary)

    def _normalize_and_cache(self, raw_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        items = []
        seen = set()
        for raw_item in raw_items:
            sku_id = _raw_sku_id(raw_item)
            if not sku_id or sku_id in seen:
                continue
            seen.add(sku_id)
            self._price_cache[sku_id] = _normalize_price(raw_item)
            items.append(_normalize_goods(raw_item))
        return items


def sign_request(params: Mapping[str, str], secret_key: str) -> str:
    base = secret_key + "".join(key + str(params[key]) for key in sorted(params)) + secret_key
    return hashlib.md5(base.encode("utf-8")).hexdigest().upper()


def build_jd_union_registry(
    config: Optional[JDUnionConfig] = None,
    transport: Optional[JDTransport] = None,
    clock: Optional[Callable[[], datetime]] = None,
) -> ToolRegistry:
    resolved = config or JDUnionConfig.from_env()
    tools = JDUnionTools(
        JDUnionClient(resolved, transport=transport, clock=clock),
        site_id=resolved.site_id,
        elite_id=resolved.elite_id,
        history_db_path=resolved.history_db_path,
    )
    registry = ToolRegistry()
    register_commerce_tools(registry, tools, provider_label="京东联盟商品源")
    register_legacy_selected_goods(registry, tools.selected_goods, "查询京粉精选商品")
    registry.register(ToolSpec("jd_promo_link", "生成京东联盟推广链接", tools.promo_link, ["sku_id"], "LOW", 60))
    if resolved.history_db_path:
        monitor_tools = PriceMonitorTools(PriceMonitorStore(resolved.history_db_path))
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


def _default_transport(
    url: str, headers: Dict[str, str], form: Dict[str, str], timeout_seconds: float
) -> Dict[str, Any]:
    body = urlencode(form).encode("utf-8")
    request = Request(url, data=body, headers=headers, method="POST")
    with urlopen(request, timeout=timeout_seconds) as response:
        raw = response.read().decode("utf-8")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise JDUnionError("JD Union returned non-object JSON")
    return value


def _unwrap_response(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    prefix = method.replace(".", "_")
    envelope = payload.get(prefix + "_responce") or payload.get(prefix + "_response")
    if not isinstance(envelope, dict):
        error = payload.get("error_response") or payload
        message = error.get("zh_desc") or error.get("msg") or error.get("message") if isinstance(error, dict) else None
        raise JDUnionError(message or "JD Union response envelope is missing")
    top_code = str(envelope.get("code", "0"))
    if top_code not in {"0", "200", "None", ""}:
        raise JDUnionError(envelope.get("errorMessage") or "JD Union top-level error", top_code)
    raw_result = (
        envelope.get("queryResult")
        or envelope.get("getResult")
        or envelope.get("result")
    )
    if isinstance(raw_result, str):
        try:
            result = json.loads(raw_result)
        except json.JSONDecodeError as exc:
            raise JDUnionError("JD Union nested result is invalid JSON") from exc
    else:
        result = raw_result
    if not isinstance(result, dict):
        raise JDUnionError("JD Union nested result is missing")
    business_code = str(result.get("code", "200"))
    if business_code not in {"0", "200"}:
        raise JDUnionError(result.get("message") or "JD Union business error", business_code)
    return result


def _normalize_goods(item: Dict[str, Any]) -> Dict[str, Any]:
    price = _normalize_price(item)
    title = item.get("skuName") or item.get("goodsName") or "未命名商品"
    image_list = (item.get("imageInfo") or {}).get("imageList") or []
    image_url = image_list[0].get("url") if image_list else item.get("imageUrl")
    category = item.get("categoryInfo") or {}
    shop = item.get("shopInfo") or {}
    commission = item.get("commissionInfo") or {}
    comments = item.get("comments") or item.get("goodsComments") or item.get("commentInfo") or {}
    comment_score = (
        comments.get("goodCommentsShare") or comments.get("goodComments")
        if isinstance(comments, dict)
        else None
    )
    if isinstance(comment_score, (int, float)) and comment_score > 1:
        comment_score = float(comment_score) / 100
    features = []
    for feature, keywords in {
        "无线": ["无线", "蓝牙"],
        "降噪": ["降噪"],
        "静音": ["静音"],
        "办公": ["办公"],
        "浅色": ["白", "浅色"],
    }.items():
        if any(keyword in title for keyword in keywords):
            features.append(feature)
    return {
        "sku_id": _raw_sku_id(item),
        "title": title,
        "brand": item.get("brandName") or shop.get("shopName"),
        "category": (
            category.get("cid3Name")
            or category.get("cid2Name")
            or category.get("cid1Name")
            or item.get("cid3Name")
            or item.get("cid2Name")
            or item.get("cid1Name")
        ),
        "current_price_cents": price["current_price_cents"],
        "lowest_price_cents": price["lowest_price_cents"],
        "comment_score": float(comment_score) if isinstance(comment_score, (int, float)) else 0.0,
        "features": features,
        "img_url": _absolute_jd_url(image_url),
        "material_url": _absolute_jd_url(item.get("materialUrl")),
        "commission_rate": _rate(
            commission.get("commissionShare")
            or item.get("commissionShare")
            or item.get("wlCommissionShare")
        ),
        "coupons": price["coupons"],
    }


def _normalize_price(item: Dict[str, Any]) -> Dict[str, Any]:
    price = item.get("priceInfo") or {}
    purchase = item.get("purchasePriceInfo") or {}
    current = _yuan_to_cents(
        purchase.get("purchasePrice")
        or price.get("price")
        or item.get("wlPrice")
        or item.get("wlprice")
        or item.get("unitPrice")
    )
    lowest = _yuan_to_cents(
        price.get("lowestPrice") or item.get("lowestPrice") or purchase.get("purchasePrice")
    )
    if current is not None and lowest is not None:
        lowest = min(current, lowest)
    coupons = []
    coupon_list = (
        (item.get("couponInfo") or {}).get("couponList")
        or item.get("couponList")
        or purchase.get("couponList")
        or []
    )
    for coupon in coupon_list:
        discount = _yuan_to_cents(coupon.get("discount"))
        if discount is None:
            continue
        coupons.append({
            "discount_cents": discount,
            "condition": coupon.get("quota"),
            "expire_at": coupon.get("useEndTime") or coupon.get("getEndTime"),
            "link": coupon.get("link"),
        })
    return {
        "current_price_cents": current,
        "lowest_price_cents": lowest,
        "lowest_price_date": None,
        "price_percentile": None,
        "coupons": coupons,
        "is_near_lowest": bool(current is not None and lowest is not None and current <= lowest * 1.05),
        "history_days": price.get("historyPriceDay"),
        "observed_at": datetime.now().isoformat(timespec="seconds"),
    }


def _yuan_to_cents(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None


def _cents_to_yuan(cents: int) -> str:
    return format(Decimal(cents) / Decimal(100), ".2f")


def _numeric_sku(value: str) -> int:
    text = str(value).strip()
    if not text.isdigit():
        raise ValueError("JD sku_id must contain digits only")
    return int(text)


def _rate(value: Any) -> Optional[float]:
    if not isinstance(value, (int, float)):
        return None
    return float(value) / 100 if value > 1 else float(value)


def _absolute_jd_url(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("//"):
        return "https:" + value
    if value.startswith("http://"):
        return "https://" + value[len("http://"):]
    if value.startswith("https://"):
        return value
    return "https://" + value.lstrip("/")


def _sort_fields(sort_by: str):
    return {
        "price_asc": ("price", "asc"),
        "price_desc": ("price", "desc"),
        "comment_score": ("comments", "desc"),
        "popularity": ("inOrderCount30DaysSku", "desc"),
    }.get(sort_by, (None, None))


def _filter_selected(
    items: List[Dict[str, Any]],
    price_min: Optional[int],
    price_max: Optional[int],
    commission_rate_min: Optional[float],
) -> List[Dict[str, Any]]:
    result = []
    for item in items:
        price = item.get("current_price_cents")
        rate = item.get("commission_rate")
        if price_min is not None and (price is None or price < price_min):
            continue
        if price_max is not None and (price is None or price > price_max):
            continue
        if commission_rate_min is not None and (rate is None or rate < commission_rate_min):
            continue
        result.append(item)
    return result


def _permission_denied(error: JDUnionError) -> bool:
    text = str(error).lower()
    return "无访问权限" in text or "无权限" in text or "permission" in text


def _filter_raw_goods(
    items: List[Dict[str, Any]],
    keyword: str,
    price_min: Optional[int],
    price_max: Optional[int],
) -> List[Dict[str, Any]]:
    terms = _keyword_terms(keyword)
    result = []
    for item in items:
        category = item.get("categoryInfo") or {}
        shop = item.get("shopInfo") or {}
        haystack = " ".join(
            str(value or "")
            for value in [
                item.get("skuName"),
                item.get("goodsName"),
                item.get("brandName"),
                shop.get("shopName") if isinstance(shop, dict) else None,
                category.get("cid1Name") if isinstance(category, dict) else None,
                category.get("cid2Name") if isinstance(category, dict) else None,
                category.get("cid3Name") if isinstance(category, dict) else None,
            ]
        ).lower()
        if terms and not _matches_keyword(keyword, terms, haystack):
            continue
        current = _normalize_price(item).get("current_price_cents")
        if price_min is not None and (current is None or current < price_min):
            continue
        if price_max is not None and (current is None or current > price_max):
            continue
        result.append(item)
    return result


def _keyword_terms(keyword: str) -> List[str]:
    normalized = keyword.strip().lower()
    terms = [normalized] if len(normalized) >= 2 else []
    category_terms = [
        "耳机",
        "键盘",
        "手机",
        "机器人",
        "咖啡机",
        "空气炸锅",
        "显示器",
        "电脑",
        "鼠标",
        "相机",
    ]
    terms.extend(term for term in category_terms if term in normalized)
    synonym_groups = {
        "游戏本": ["游戏本", "电竞本", "游戏笔记本"],
        "电脑": ["电脑", "笔记本", "笔记本电脑", "台式机", "主机"],
        "耳机": ["耳机", "耳麦", "headphone", "headset"],
        "手机": ["手机", "智能手机", "iphone"],
    }
    for trigger, synonyms in synonym_groups.items():
        if trigger in normalized:
            terms.extend(synonyms)
    return list(dict.fromkeys(terms))


def _matches_keyword(keyword: str, terms: List[str], haystack: str) -> bool:
    normalized = keyword.lower()
    if "游戏本" in normalized or "电竞本" in normalized or "游戏笔记本" in normalized:
        # 配件标题中泛化出现“电脑/笔记本”不足以判定相关；要求出现笔记本专用组合词，
        # 可以排除音箱、线材和显示器。
        accessory_terms = (
            "电脑包",
            "背包",
            "内胆包",
            "保护套",
            "贴膜",
            "支架",
            "散热器",
            "充电器",
            "电源",
            "数据线",
            "显示器",
            "便携屏",
            "音响",
            "键盘",
            "鼠标",
            "配件",
        )
        return not any(term in haystack for term in accessory_terms) and any(
            term in haystack for term in ("游戏本", "电竞本", "游戏笔记本")
        )
    return any(term in haystack for term in terms)


def _rank_id_for_keyword(keyword: str) -> int:
    normalized = keyword.lower()
    mappings = [
        (200001, ["食品", "酒", "零食", "饮料"]),
        (200002, ["清洁", "洗衣", "纸巾"]),
        (200003, ["美妆", "护肤", "洗护", "个护"]),
        (200004, ["医药", "保健"]),
        (200005, ["生鲜", "水果", "蔬菜", "肉"]),
        (200006, ["电脑", "游戏本", "手机", "耳机", "数码", "家电", "相机"]),
        (200007, ["家居", "家具", "日用"]),
        (200008, ["服装", "鞋", "箱包", "时尚"]),
    ]
    for rank_id, terms in mappings:
        if any(term in normalized for term in terms):
            return rank_id
    return 200000


def _elite_id_for_keyword(keyword: str, default: int) -> int:
    normalized = keyword.lower()
    if any(term in normalized for term in ("电脑", "游戏本", "手机", "耳机", "数码", "家电", "相机")):
        return 24
    return default


def _flatten_goods_data(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    flattened = []
    for item in value:
        if not isinstance(item, dict):
            continue
        wrapped = item.get("rankGoodsResp")
        flattened.append(wrapped if isinstance(wrapped, dict) else item)
    return flattened


def _raw_sku_id(item: Dict[str, Any]) -> Optional[str]:
    for key in ("skuId", "itemId", "spuid"):
        value = item.get(key)
        if value is not None and str(value).strip().isdigit():
            return str(value).strip()
    material_url = item.get("materialUrl")
    if isinstance(material_url, str):
        match = re.search(r"/(\d+)\.html", material_url)
        if match:
            return match.group(1)
    return None
