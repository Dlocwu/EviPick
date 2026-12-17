from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from ..observability import logger


AntPlanetTransport = Callable[[str, Dict[str, str], Dict[str, Any], float], Any]


class AntPlanetJDError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "ANT_PLANET_ERROR",
        retryable: bool = False,
    ) -> None:
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class AntPlanetJDConfig:
    api_key: str
    endpoint: str = "https://api-gw.haojingke.com/index.php/api/platform/openapi"
    timeout_seconds: float = 20.0
    cache_ttl_seconds: float = 900.0
    page_size: int = 20

    def __post_init__(self) -> None:
        if not self.endpoint.startswith("https://"):
            raise ValueError("EVIPICK_ANT_PLANET_ENDPOINT must use HTTPS")
        if self.timeout_seconds <= 0:
            raise ValueError("EVIPICK_ANT_PLANET_TIMEOUT_SECONDS must be positive")
        if self.cache_ttl_seconds < 0:
            raise ValueError("EVIPICK_ANT_PLANET_CACHE_TTL_SECONDS must be non-negative")
        if not 1 <= self.page_size <= 100:
            raise ValueError("EVIPICK_ANT_PLANET_PAGE_SIZE must be between 1 and 100")

    @property
    def enabled(self) -> bool:
        return bool(self.api_key.strip())

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "AntPlanetJDConfig":
        env = os.environ if environ is None else environ
        return cls(
            api_key=env.get("HAOJINGKE_API_KEY", "").strip(),
            endpoint=env.get(
                "EVIPICK_ANT_PLANET_ENDPOINT",
                "https://api-gw.haojingke.com/index.php/api/platform/openapi",
            ).strip(),
            timeout_seconds=float(env.get("EVIPICK_ANT_PLANET_TIMEOUT_SECONDS", "20")),
            cache_ttl_seconds=float(env.get("EVIPICK_ANT_PLANET_CACHE_TTL_SECONDS", "900")),
            page_size=int(env.get("EVIPICK_ANT_PLANET_PAGE_SIZE", "20")),
        )


class AntPlanetJDTools:
    """访问京东本身之前，先搜索蚂蚁星球聚合的京东商品目录。"""

    def __init__(
        self,
        config: AntPlanetJDConfig,
        transport: Optional[AntPlanetTransport] = None,
    ) -> None:
        self.config = config
        self.transport = transport or _default_transport
        self._cache: Dict[str, tuple] = {}
        self._price_cache: Dict[str, Dict[str, Any]] = {}

    async def search(
        self,
        keyword: str,
        price_min: Optional[int] = None,
        price_max: Optional[int] = None,
        sort_by: str = "comment_score",
        page_size: int = 20,
        _idempotency_key: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        del _idempotency_key
        if not self.config.enabled:
            raise AntPlanetJDError(
                "HAOJINGKE_API_KEY is not configured",
                code="ANT_PLANET_NOT_CONFIGURED",
            )
        clean_keyword = str(keyword).strip()
        if not clean_keyword:
            raise AntPlanetJDError("keyword is required", code="ANT_PLANET_INVALID_INPUT")
        limit = max(1, min(int(page_size or self.config.page_size), self.config.page_size))
        cache_key = json.dumps(
            [clean_keyword, price_min, price_max, sort_by, limit],
            ensure_ascii=False,
        )
        cached = self._cache.get(cache_key)
        if cached and time.monotonic() - cached[0] <= self.config.cache_ttl_seconds:
            result = dict(cached[1])
            result["cache_hit"] = True
            return result

        payload = {
            "type": "goodslist",
            "source_type": 1,
            "iscoupon": 0,
            "keyword": clean_keyword,
            "page": 1,
            "pagesize": limit,
            "apikey": self.config.api_key,
        }
        started = time.monotonic()
        log = logger("ant_planet")
        log.info("search.start keyword_chars=%d page_size=%d", len(clean_keyword), limit)
        try:
            raw = await asyncio.to_thread(
                self.transport,
                self.config.endpoint,
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "User-Agent": "EviPick/1.0",
                },
                payload,
                self.config.timeout_seconds,
            )
        except HTTPError as exc:
            raise AntPlanetJDError(
                "HTTP %d" % exc.code,
                code="ANT_PLANET_HTTP_ERROR",
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AntPlanetJDError(
                "network request failed",
                code="ANT_PLANET_UNAVAILABLE",
            ) from exc
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise AntPlanetJDError(
                "invalid API response",
                code="ANT_PLANET_INVALID_RESPONSE",
            ) from exc

        if not isinstance(raw, dict):
            raise AntPlanetJDError(
                "response must be an object",
                code="ANT_PLANET_INVALID_RESPONSE",
            )
        status = str(raw.get("status_code", ""))
        if status != "200":
            raise AntPlanetJDError(
                str(raw.get("message") or "API returned an error")[:160],
                code="ANT_PLANET_API_ERROR",
            )
        rows = raw.get("data")
        if not isinstance(rows, list):
            raise AntPlanetJDError(
                "response data must be a list",
                code="ANT_PLANET_INVALID_RESPONSE",
            )

        observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        items = [
            item
            for item in (_normalize_row(row, observed_at) for row in rows)
            if item is not None
        ]
        if price_min is not None:
            items = [item for item in items if item["current_price_cents"] >= price_min]
        if price_max is not None:
            items = [item for item in items if item["current_price_cents"] <= price_max]
        if sort_by == "price_asc":
            items.sort(key=lambda item: item["current_price_cents"])
        elif sort_by == "price_desc":
            items.sort(key=lambda item: item["current_price_cents"], reverse=True)
        items = items[:limit]
        if not items:
            log.warning(
                "search.finish status=empty elapsed_ms=%d raw_rows=%d",
                int((time.monotonic() - started) * 1000),
                len(rows),
            )
            raise AntPlanetJDError(
                "no usable products returned",
                code="ANT_PLANET_EMPTY_RESULT",
            )

        for item in items:
            self._price_cache[item["sku_id"]] = {
                "current_price_cents": item["current_price_cents"],
                "original_price_cents": item.get("original_price_cents"),
                "price_source": "ant_planet_aggregated_jd",
                "price_scope": "third_party_aggregated_reference",
                "source_url": item["material_url"],
                "coupons": [],
                "observed_at": observed_at,
                "history_quality": "no_data",
                "analysis_ready": False,
                "timing_ready": False,
            }
        result = {
            "items": items,
            "source": "ant_planet_jd_public",
            "price_source": "ant_planet_aggregated_jd",
            "price_scope": "third_party_aggregated_reference",
            "provider": "ant_planet_haojingke",
            "third_party": True,
            "observed_at": observed_at,
            "candidate_count": len(items),
            "total_count": _safe_int(raw.get("total"), len(rows)),
            "cache_hit": False,
            "warning": "third_party_aggregated_price_may_differ_from_jd_search_and_checkout",
        }
        self._cache[cache_key] = (time.monotonic(), dict(result))
        log.info(
            "search.finish status=ok elapsed_ms=%d raw_rows=%d selected=%d",
            int((time.monotonic() - started) * 1000),
            len(rows),
            len(items),
        )
        return result

    async def price_info(self, sku_ids: List[str], _idempotency_key: str = "") -> Dict[str, Any]:
        del _idempotency_key
        prices = {
            str(sku_id): self._price_cache[str(sku_id)]
            for sku_id in sku_ids[:100]
            if str(sku_id) in self._price_cache
        }
        return {
            "prices": prices,
            "source": "ant_planet_jd_public",
            "price_source": "ant_planet_aggregated_jd",
            "price_scope": "third_party_aggregated_reference",
            "provider": "ant_planet_haojingke",
            "third_party": True,
            "warning": "third_party_aggregated_price_may_differ_from_jd_search_and_checkout",
        }

    def health(self) -> Dict[str, Any]:
        return {
            "ant_planet_ready": self.config.enabled,
            "ant_planet_provider": "haojingke" if self.config.enabled else None,
        }


class JDSearchWithBrowserFallback:
    """优先使用蚂蚁星球，仅在用户明确授权浏览器后访问京东。"""

    def __init__(self, primary: AntPlanetJDTools, browser: Any) -> None:
        self.primary = primary
        self.browser = browser
        self.history_store = getattr(browser, "history_store", None)
        self._last_source = ""

    async def search(
        self,
        allow_browser_fallback: bool = False,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            result = await self.primary.search(**kwargs)
            self._last_source = "ant_planet"
            result["fallback_used"] = False
            return result
        except AntPlanetJDError as exc:
            logger("ant_planet").warning(
                "fallback.required reason=%s browser_allowed=%s",
                exc.code,
                allow_browser_fallback,
            )
            if not allow_browser_fallback:
                raise AntPlanetJDError(
                    "Ant Planet is unavailable or returned no products; browser consent is required",
                    code="JD_BROWSER_CONSENT_REQUIRED",
                ) from exc
            result = await self.browser.search(**kwargs)
            self._last_source = "browser"
            result["fallback_used"] = True
            result["fallback_reason"] = exc.code
            return result

    async def offer_details(self, **kwargs: Any) -> Dict[str, Any]:
        if self._last_source == "ant_planet":
            return await self.primary.price_info(**kwargs)
        if self._last_source == "browser":
            return await self.browser.offer_details(**kwargs)
        raise AntPlanetJDError(
            "a successful search must run before price lookup",
            code="ANT_PLANET_SEARCH_REQUIRED",
        )

    async def price_info(self, **kwargs: Any) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.offer_details(**kwargs)

    async def price_history(self, **kwargs: Any) -> Dict[str, Any]:
        return await self.browser.price_history(**kwargs)

    async def timing_advisor(self, **kwargs: Any) -> Dict[str, Any]:
        """为早于 commerce_* 工具协议的集成保留的已弃用方法别名。"""
        return await self.price_history(**kwargs)

    def health(self) -> Dict[str, Any]:
        result = dict(self.browser.health())
        result.update(self.primary.health())
        result["browser_fallback_ready"] = result.get("status") == "ready"
        return result


def _default_transport(
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout_seconds: float,
) -> Any:
    # macOS 系统自带的 Python 3.9 使用 LibreSSL 2.8，无法稳定完成此服务商的
    # TLS 握手；curl 使用平台 TLS 栈。表单数据通过标准输入传递，避免 API 密钥
    # 出现在进程列表中。
    command = [
        "curl",
        "--silent",
        "--show-error",
        "--fail-with-body",
        "--max-time",
        str(max(1, int(timeout_seconds))),
        "--max-filesize",
        "5242880",
        "--request",
        "POST",
    ]
    for name, value in headers.items():
        command.extend(["--header", "%s: %s" % (name, value)])
    command.extend(["--data-binary", "@-", url])
    try:
        completed = subprocess.run(
            command,
            input=urlencode(payload).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds + 2,
            check=False,
        )
    except FileNotFoundError as exc:
        raise URLError("curl is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("request timed out") from exc
    if completed.returncode != 0:
        raise URLError("request failed with curl exit code %d" % completed.returncode)
    return json.loads(completed.stdout.decode("utf-8"))


def _normalize_row(row: Any, observed_at: str) -> Optional[Dict[str, Any]]:
    if not isinstance(row, dict):
        return None
    sku_id = str(row.get("skuId") or "").strip()
    title = str(row.get("skuName") or "").strip()
    price = _price_cents(row.get("wlPrice"))
    if not sku_id or not title or price is None:
        return None
    url = str(row.get("materiaUrl") or "").strip()
    if not url.startswith("https://"):
        return None
    sales = _safe_int(row.get("sales"), 0)
    category = str(row.get("cname") or "").strip()
    return {
        "sku_id": sku_id,
        "title": title,
        "category": category or None,
        "current_price_cents": price,
        "original_price_cents": None,
        "discounted_price_cents": _price_cents(row.get("wlPrice_after")),
        "shop_name": None,
        "is_self_operated": str(row.get("owner") or "").lower() == "g",
        "comment_score": 0.0,
        "comment_count": None,
        "sales_text": str(sales) if sales else None,
        "material_url": url,
        "source_url": url,
        "image_url": row.get("picUrl"),
        "stock_available": True,
        "features": [category] if category else [],
        "observed_at": observed_at,
        "data_source": "ant_planet_jd_public",
    }


def _price_cents(value: Any) -> Optional[int]:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
