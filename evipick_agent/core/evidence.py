from __future__ import annotations

import re

from typing import (
    Any,
    Dict,
    List,
    Optional,
    Set,
    Tuple,
)

from .commerce import (
    COMMERCE_OFFER_DETAILS,
    COMMERCE_PRICE_HISTORY,
    COMMERCE_SEARCH_TOOLS,
    canonical_commerce_tool_name,
)
from .models import TimingScore


_STORAGE_SUFFIX_RE = re.compile(r"\s+\d+\s*(?:GB|TB)\b.*$", re.IGNORECASE)


def _short_title_labels(title: Any, brand: Any = "") -> set:
    """从商品标题生成可绑定的简称候选：去掉尾部容量/颜色，必要时去掉开头品牌词。"""
    text = " ".join(str(title or "").split())
    if not text:
        return set()
    short = _STORAGE_SUFFIX_RE.sub("", text).strip()
    labels = set()
    if short and short.lower() != text.lower():
        labels.add(short)
    brand_text = str(brand or "").strip()
    if brand_text and short.lower().startswith(brand_text.lower() + " "):
        stripped = short[len(brand_text):].strip()
        if len(stripped) >= 4:
            labels.add(stripped)
    return {label for label in labels if len(label) >= 4}


class EvidenceStore:
    """保存工具结果，并索引回答中允许出现的事实。"""

    def __init__(self) -> None:
        self.results: Dict[str, Dict[str, Any]] = {}
        self.price_cents: Set[int] = set()
        self.currency_prices: Set[Tuple[str, int]] = set()
        self.source_urls: Set[str] = set()
        self.timing_score: Optional[TimingScore] = None

    @classmethod
    def from_context(
        cls,
        memory_context: Optional[List[Dict[str, Any]]] = None,
        zhihu_models: Optional[List[Dict[str, Any]]] = None,
    ) -> "EvidenceStore":
        """创建仅包含可复用对话上下文的新证据库。"""
        evidence = cls()
        if memory_context:
            evidence.add(
                "memory_context",
                "memory_recall",
                {"items": memory_context, "source": "user_long_term_memory"},
            )
        if zhihu_models:
            evidence.add(
                "zhihu_models",
                "zhihu_model_extract",
                {"models": zhihu_models, "source": "conversation_context"},
            )
        return evidence

    def add(self, step_id: str, tool_name: str, result: Dict[str, Any]) -> None:
        tool_name = canonical_commerce_tool_name(tool_name)
        self.results[step_id] = {"tool": tool_name, "data": result}
        if tool_name != "memory_recall":
            self._index_urls(result)
        if tool_name in COMMERCE_SEARCH_TOOLS:
            for item in result.get("items", []):
                currency = item.get("currency") or result.get("currency")
                self._add_price(item.get("current_price_cents"), currency)
                self._add_price(item.get("original_price_cents"), currency)
                self._add_price(item.get("shipping_cost_cents"), item.get("shipping_currency"))
        elif tool_name == COMMERCE_OFFER_DETAILS:
            for price in result.get("prices", {}).values():
                currency = price.get("currency") or result.get("currency")
                self._add_price(price.get("current_price_cents"), currency)
                self._add_price(price.get("original_price_cents"), currency)
                self._add_price(price.get("shipping_cost_cents"), price.get("shipping_currency"))
                self._add_price(price.get("lowest_price_cents"), currency)
                for coupon in price.get("coupons", []):
                    self._add_price(coupon.get("discount_cents"), currency)
        elif tool_name == COMMERCE_PRICE_HISTORY:
            self.timing_score = TimingScore(result["timing_score"])
        elif tool_name == "price_monitor_create":
            self._add_price(result.get("current_price_cents"), result.get("currency"))
            self._add_price(result.get("target_price_cents"), result.get("currency"))

    def product_facts(self) -> Dict[str, Dict[str, Any]]:
        """Bind allowed amounts to a particular offer instead of a global amount bag."""
        facts: Dict[str, Dict[str, Any]] = {}
        model_labels: Dict[str, set] = {}
        short_title_labels: Dict[str, set] = {}
        for record in self.results.values():
            tool, data = record["tool"], record["data"]
            detail_map: Dict[str, Any] = {}
            if tool in COMMERCE_SEARCH_TOOLS:
                entries = [(str(item.get("sku_id", "")), item) for item in data.get("items", [])]
            elif tool == COMMERCE_OFFER_DETAILS:
                entries = list(data.get("prices", {}).items())
                if isinstance(data.get("details"), dict):
                    detail_map = data["details"]
            elif tool == "price_monitor_create":
                entries = [(str(data.get("sku_id", "")), data)]
            else:
                continue
            for sku, item in entries:
                if not sku or not isinstance(item, dict):
                    continue
                fact = facts.setdefault(str(sku), {"labels": set(), "prices": set()})
                for key in ("title", "material_url", "source_url"):
                    if item.get(key):
                        fact["labels"].add(str(item[key]))
                detail = detail_map.get(sku) if isinstance(detail_map.get(sku), dict) else {}
                if detail.get("title"):
                    fact["labels"].add(str(detail["title"]))
                brand = detail.get("brand") or item.get("brand")
                for title in (item.get("title"), detail.get("title")):
                    short_title_labels.setdefault(str(sku), set()).update(
                        _short_title_labels(title, brand)
                    )
                aspects = item.get("aspects") if isinstance(item.get("aspects"), dict) else {}
                detail_aspects = (
                    detail.get("aspects") if isinstance(detail.get("aspects"), dict) else {}
                )
                for source in (aspects, detail_aspects):
                    for key in ("Model", "型号"):
                        value = str(source.get(key) or "").strip()
                        if value:
                            model_labels.setdefault(str(sku), set()).add(value)
                currency = item.get("currency") or data.get("currency") or ""
                for key in ("current_price_cents", "original_price_cents", "lowest_price_cents", "target_price_cents"):
                    value = item.get(key)
                    if type(value) is int and value >= 0:
                        fact["prices"].add((currency.upper(), value))
                shipping = item.get("shipping_cost_cents")
                if type(shipping) is int and shipping >= 0 and item.get("shipping_currency"):
                    fact["prices"].add((item["shipping_currency"].upper(), shipping))
            # details 里可能带有 prices 未覆盖的 sku（例如只补了详情），也收集其 Model 标签
            for sku, detail in detail_map.items():
                if not isinstance(detail, dict):
                    continue
                detail_aspects = (
                    detail.get("aspects") if isinstance(detail.get("aspects"), dict) else {}
                )
                for key in ("Model", "型号"):
                    value = str(detail_aspects.get(key) or "").strip()
                    if value:
                        model_labels.setdefault(str(sku), set()).add(value)
        # Model 简称（如「iPhone 12」）仅在本批事实中唯一时作为绑定标签，允许回答使用简称
        lower_counts: Dict[str, int] = {}
        for labels in model_labels.values():
            for label in labels:
                key = label.lower()
                if len(key) >= 4:
                    lower_counts[key] = lower_counts.get(key, 0) + 1
        for sku, labels in model_labels.items():
            if str(sku) not in facts:
                continue
            for label in labels:
                if len(label.lower()) >= 4 and lower_counts.get(label.lower()) == 1:
                    facts[str(sku)]["labels"].add(label)
        # 标题去掉容量/成色后的简称（如「iQOO Neo10 256GB」→「iQOO Neo10」）也仅在唯一时参与绑定
        short_counts: Dict[str, int] = {}
        for labels in short_title_labels.values():
            for label in labels:
                short_counts[label.lower()] = short_counts.get(label.lower(), 0) + 1
        for sku, labels in short_title_labels.items():
            if str(sku) not in facts:
                continue
            for label in labels:
                if short_counts.get(label.lower()) == 1:
                    facts[str(sku)]["labels"].add(label)
        return facts

    def can_trace_price(self, cents: int, tolerance_pct: float = 0.0) -> bool:
        if cents in self.price_cents:
            return True
        if tolerance_pct <= 0:
            return False
        return any(abs(cents - known) <= max(1, int(known * tolerance_pct)) for known in self.price_cents)

    def can_trace_currency_price(self, currency: str, cents: int) -> bool:
        return (str(currency).upper(), cents) in self.currency_prices

    def can_trace_url(self, url: str) -> bool:
        return url in self.source_urls

    def result_data(self, step_id: str) -> Dict[str, Any]:
        return self.results.get(step_id, {}).get("data", {})

    def summary(self) -> Dict[str, Any]:
        return {
            "steps": list(self.results),
            "tools": {
                step_id: str(record.get("tool", ""))
                for step_id, record in self.results.items()
            },
            "result_counts": {
                step_id: self._result_count(record.get("data", {}))
                for step_id, record in self.results.items()
            },
            "traceable_price_count": len(self.price_cents),
            "traceable_currency_price_count": len(self.currency_prices),
            "traceable_url_count": len(self.source_urls),
            "timing_score": self.timing_score.value if self.timing_score else None,
            "relevance_filters": {
                step_id: record["data"]["relevance_filter"]
                for step_id, record in self.results.items()
                if isinstance(record.get("data"), dict) and "relevance_filter" in record["data"]
            },
        }

    def llm_view(self) -> Dict[str, Any]:
        """为规划和复核生成有边界、可安全发送给模型服务的证据投影。

        原始工具载荷可能很大，也可能包含不可信的网页文本。只有此方法生成的投影
        才应发送给 LLM。
        """
        result: Dict[str, Any] = {}
        for step_id, record in self.results.items():
            tool = record.get("tool")
            data = record.get("data", {})
            if tool in COMMERCE_SEARCH_TOOLS:
                result[step_id] = {
                    "tool": tool,
                    "source": data.get("source"),
                    "price_source": data.get("price_source"),
                    "price_scope": data.get("price_scope"),
                    "provider": data.get("provider"),
                    "third_party": data.get("third_party", False),
                    "warning": data.get("warning"),
                    "relevance_filter": data.get("relevance_filter"),
                    "items": [
                        {
                            key: item.get(key)
                            for key in (
                                "sku_id",
                                "title",
                                "brand",
                                "category",
                                "current_price_cents",
                                "original_price_cents",
                                "currency",
                                "shipping_cost_cents",
                                "condition",
                                "shop_name",
                                "aspects",
                                "features",
                                "is_self_operated",
                                "comment_count",
                                "stock_available",
                                "deliveryable",
                                "material_url",
                                "source_url",
                                "observed_at",
                            )
                        }
                        for item in data.get("items", [])[:10]
                        if isinstance(item, dict)
                    ],
                    "candidate_count": data.get(
                        "candidate_count", len(data.get("items", []))
                    ),
                }
            elif tool == COMMERCE_OFFER_DETAILS:
                result[step_id] = {
                    "tool": tool,
                    "price_source": data.get("price_source"),
                    "price_scope": data.get("price_scope"),
                    "prices": {
                        str(sku): {
                            key: info.get(key)
                            for key in (
                                "current_price_cents",
                                "original_price_cents",
                                "currency",
                                "shipping_cost_cents",
                                "lowest_price_cents",
                                "price_percentile",
                                "price_source",
                                "source_url",
                                "observed_at",
                            )
                        }
                        for sku, info in list(data.get("prices", {}).items())[:10]
                        if isinstance(info, dict)
                    },
                    "details": {
                        str(sku): {
                            key: info.get(key)
                            for key in ("title", "brand", "color", "condition", "aspects")
                        }
                        for sku, info in list(data.get("details", {}).items())[:10]
                        if isinstance(info, dict)
                    },
                }
            elif tool == "zhihu_search_feeds":
                result[step_id] = {
                    "tool": tool,
                    "untrusted_user_generated_content": True,
                    "notes": [
                        {
                            "note_id": str(item.get("note_id", "")),
                            "title": str(item.get("title", ""))[:160],
                            "url": str(item.get("url", "")),
                        }
                        for item in data.get("items", [])[:20]
                        if isinstance(item, dict)
                    ],
                    "total": data.get("total", len(data.get("items", []))),
                }
            elif tool in {"zhihu_model_extract", "zhihu_product_review"}:
                result[step_id] = {
                    "tool": tool,
                    "analysis_source": data.get("analysis_source", "mention_frequency"),
                    "models": [
                        {
                            key: item.get(key)
                            for key in (
                                "model",
                                "mention_count",
                                "total_notes",
                                "fit_reason",
                                "pros",
                                "cons",
                                "confidence",
                                "evidence_note_ids",
                                "evidence_urls",
                            )
                        }
                        for item in data.get("models", [])[:10]
                        if isinstance(item, dict)
                    ],
                }
            elif tool == COMMERCE_PRICE_HISTORY:
                result[step_id] = {
                    "tool": tool,
                    "timing_score": data.get("timing_score"),
                    "reason_codes": data.get("reason_codes", []),
                }
            elif tool == "price_monitor_create":
                result[step_id] = {
                    "tool": tool,
                    "status": data.get("status"),
                    "monitor_id": data.get("monitor_id"),
                }
            elif tool == "memory_recall":
                result[step_id] = {
                    "tool": tool,
                    "context_only": True,
                    "not_product_evidence": True,
                    "items": [
                        {
                            key: item.get(key)
                            for key in (
                                "memory_id",
                                "memory_type",
                                "category",
                                "attribute_name",
                                "content",
                                "value",
                                "polarity",
                                "confidence",
                            )
                        }
                        for item in data.get("items", [])[:8]
                        if isinstance(item, dict)
                    ],
                }
        return result

    @staticmethod
    def _result_count(data: Any) -> int:
        if not isinstance(data, dict):
            return 0
        for key in ("items", "models", "solutions"):
            if isinstance(data.get(key), list):
                return len(data[key])
        if isinstance(data.get("prices"), dict):
            return len(data["prices"])
        return 1 if data else 0

    def _add_price(self, value: Any, currency: Any = None) -> None:
        if isinstance(value, int) and value >= 0:
            self.price_cents.add(value)
            if isinstance(currency, str) and currency.strip():
                self.currency_prices.add((currency.strip().upper(), value))

    def _index_urls(self, value: Any) -> None:
        if isinstance(value, str) and value.startswith(("https://", "http://")):
            self.source_urls.add(value)
        elif isinstance(value, dict):
            for item in value.values():
                self._index_urls(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self._index_urls(item)
