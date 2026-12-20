"""候选商品 LLM 维度打分器（体验口碑 / 影像创作 / 外观设计）。

混合策略 C 中，结构化数据缺失的三个维度由一次批量 LLM 调用估分：
- 只发送白名单字段（标题/品牌/颜色/成色/价格/结构化参数），截断长度，避免把不可信长文本直接交给模型
- 模型失败或返回非法结构时回退为空 dict，由调用方使用中性分 5.0，不阻断主流程
"""
from __future__ import annotations

import json
from typing import (
    Any,
    Dict,
    Mapping,
    Optional,
    Sequence,
)

from ..core.prompts import PERSONA_SCORER_PROMPT
from .schemas import LLMMessage
from .providers import BaseLLMProvider

SCORING_DIMENSIONS = ("experience_reputation", "imaging", "design")

SCORE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string"},
                    "experience_reputation": {"type": "number", "minimum": 0, "maximum": 10},
                    "imaging": {"type": "number", "minimum": 0, "maximum": 10},
                    "design": {"type": "number", "minimum": 0, "maximum": 10},
                },
                "required": ["sku_id", "experience_reputation", "imaging", "design"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["scores"],
    "additionalProperties": False,
}

_MAX_TITLE = 120
_MAX_SHORT = 60
_MAX_ASPECT_ENTRIES = 12
_MAX_ASPECT_VALUE = 40
_MAX_DESCRIPTION = 500


def _short_text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _clamp(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return round(min(max(number, 0.0), 10.0), 2)


def _aspects_payload(
    item: Mapping[str, Any], detail: Mapping[str, Any]
) -> Dict[str, str]:
    source = detail.get("aspects") if isinstance(detail.get("aspects"), Mapping) else item.get("aspects")
    if not isinstance(source, Mapping):
        return {}
    payload: Dict[str, str] = {}
    for key, value in list(source.items())[:_MAX_ASPECT_ENTRIES]:
        name = _short_text(key, _MAX_SHORT)
        text = _short_text(value, _MAX_ASPECT_VALUE)
        if name and text:
            payload[name] = text
    return payload


def _price_text(item: Mapping[str, Any]) -> Optional[str]:
    cents = item.get("current_price_cents")
    if not isinstance(cents, int) or isinstance(cents, bool) or cents < 0:
        return None
    currency = str(item.get("currency") or "").strip().upper() or "USD"
    return "%s %.2f" % (currency, cents / 100.0)


class LLMPersonaScorer:
    """一次批量调用给候选池的 体验口碑/影像创作/外观设计 三个维度打分。"""

    PROMPT_VERSION = "v1"

    def __init__(
        self,
        provider: BaseLLMProvider,
        agent_instructions: str = "",
        include_images: bool = False,
        max_images: int = 10,
        cache: Any = None,
        prompt_version: Optional[str] = None,
    ) -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions
        self.include_images = include_images
        self.max_images = max(int(max_images), 0)
        self.cache = cache
        self.prompt_version = prompt_version or self.PROMPT_VERSION

    async def score(
        self,
        items: Sequence[Mapping[str, Any]],
        details: Optional[Mapping[str, Mapping[str, Any]]] = None,
        max_items: int = 20,
    ) -> Dict[str, Dict[str, float]]:
        details = details or {}
        selected = []
        seen = set()
        for item in list(items)[: max(int(max_items), 0)]:
            if not isinstance(item, Mapping):
                continue
            sku = str(item.get("sku_id") or "").strip()
            if not sku or sku in seen:
                continue
            seen.add(sku)
            selected.append((sku, item))
        cached_scores: Dict[str, Dict[str, float]] = {}
        if self.cache is not None:
            try:
                cached_scores = self.cache.get_scores(
                    [sku for sku, _ in selected], self.prompt_version
                )
            except Exception:  # noqa: BLE001 - 缓存失败不阻断打分
                cached_scores = {}
        pending = [(sku, item) for sku, item in selected if sku not in cached_scores]
        if not pending:
            return cached_scores

        payload_items = []
        allowed = set()
        image_urls: list = []
        for sku, item in pending:
            allowed.add(sku)
            detail = details.get(sku) if isinstance(details.get(sku), Mapping) else {}
            payload: Dict[str, Any] = {
                "sku_id": sku,
                "title": _short_text(item.get("title"), _MAX_TITLE),
                "brand": _short_text(detail.get("brand") or item.get("brand"), _MAX_SHORT),
                "color": _short_text(detail.get("color") or item.get("color"), _MAX_SHORT),
                "condition": _short_text(item.get("condition") or detail.get("condition"), _MAX_SHORT),
                "aspects": _aspects_payload(item, detail),
            }
            price = _price_text(item)
            if price:
                payload["price"] = price
            description = _short_text(
                detail.get("description") or item.get("description"), _MAX_DESCRIPTION
            )
            if description:
                payload["description"] = description
            if self.include_images and len(image_urls) < self.max_images:
                image_url = str(detail.get("img_url") or item.get("img_url") or "").strip()
                if image_url:
                    payload["image_index"] = len(image_urls)
                    image_urls.append(image_url)
            payload_items.append(payload)
        if not payload_items:
            return cached_scores

        system = PERSONA_SCORER_PROMPT.render(self.agent_instructions)
        messages = [
            LLMMessage("system", system),
            LLMMessage(
                "user",
                json.dumps({"items": payload_items}, ensure_ascii=False, separators=(",", ":")),
                images=tuple(image_urls),
            ),
        ]
        try:
            data = await self.provider.complete_json(
                messages, SCORE_SCHEMA, max_tokens=800, temperature=0
            )
        except Exception:  # noqa: BLE001 - 打分失败回退中性分，不阻断推荐主流程
            return cached_scores
        fresh = _normalize_scores(data, allowed)
        if fresh and self.cache is not None:
            try:
                self.cache.set_scores(fresh, self.prompt_version)
            except Exception:  # noqa: BLE001 - 缓存写入失败不影响本次结果
                pass
        merged = dict(cached_scores)
        merged.update(fresh)
        return merged


def _normalize_scores(data: Any, allowed: set) -> Dict[str, Dict[str, float]]:
    if not isinstance(data, Mapping):
        return {}
    raw = data.get("scores")
    if not isinstance(raw, list):
        # 模型偶尔把数组放在 items/results/data 等键下，做宽松兼容
        for key in ("items", "results", "data", "list"):
            candidate = data.get(key)
            if isinstance(candidate, list):
                raw = candidate
                break
    if not isinstance(raw, list):
        return {}
    result: Dict[str, Dict[str, float]] = {}
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        sku = str(entry.get("sku_id") or "").strip()
        if sku not in allowed:
            continue
        dims: Dict[str, float] = {}
        for dim in SCORING_DIMENSIONS:
            value = _clamp(entry.get(dim))
            if value is not None:
                dims[dim] = value
        if dims:
            result[sku] = dims
    return result
