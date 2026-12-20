"""角色化推荐：候选池构建（硬筛 + 去重）与角色权重排序。

流程：
  搜索候选 → 硬筛（预算/字段有效）→ 去重与近似剔除 → 6 维打分（混合策略 C）
  → 角色权重加权排序 → 前 3 款推荐

设计约束：
- 角色只能改变候选排序，不能改变候选集合，也不能改写价格/参数等事实。
- 打分尽量确定性（性价比、性能参数、品牌品质），无结构化数据的维度由 LLM 估分注入。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

DIMENSIONS: Tuple[str, ...] = (
    "cost_performance",
    "performance",
    "brand_quality",
    "experience_reputation",
    "imaging",
    "design",
)

DIMENSION_LABELS: Dict[str, str] = {
    "cost_performance": "性价比",
    "performance": "性能参数",
    "brand_quality": "品牌品质",
    "experience_reputation": "体验口碑",
    "imaging": "影像创作",
    "design": "外观设计",
}

NEUTRAL_SCORE = 5.0

_STORAGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(tb|gb|mb)", re.IGNORECASE)
_GEN_RE = re.compile(r"(\d{1,4})")


@dataclass(frozen=True)
class Persona:
    persona_id: str
    name: str
    tagline: str
    tags: Tuple[str, ...]
    categories: Tuple[str, ...]
    catchphrase: str
    voice: str
    weights: Mapping[str, float]


PERSONAS: Dict[str, Persona] = {
    "laoluo": Persona(
        "laoluo", "老罗", "只讲划算，大牌低价也敢推",
        ("性价比", "大牌", "理性"), ("全品类数码",),
        "这价能买到这配置，交个朋友",
        "像直播间跟老铁唠嗑，直来直去、短句多，先报价格再讲值不值，爱用反问和自嘲，不端架子。",
        {"cost_performance": 9, "performance": 7, "brand_quality": 7,
         "experience_reputation": 6, "imaging": 3, "design": 4},
    ),
    "hetongxue": Persona(
        "hetongxue", "何同学", "讲体验讲故事，用着舒服最重要",
        ("体验", "人文", "设计"), ("全品类数码",),
        "参数够用就行，关键是用着爽",
        "语速慢、有画面感，爱用生活场景打比方，温和克制里带点文艺气，不喊口号。",
        {"cost_performance": 5, "performance": 4, "brand_quality": 9,
         "experience_reputation": 8, "imaging": 5, "design": 9},
    ),
    "tim": Persona(
        "tim", "Tim", "影像创作向，画质说话",
        ("影像", "创作", "专业"), ("相机", "影像设备"),
        "先看画质和创作生态",
        "创作向表达，爱聊画面、焦段、色彩和后期空间，理性里带点热情，常说“说实话”“我更在意的是”。",
        {"cost_performance": 4, "performance": 7, "brand_quality": 7,
         "experience_reputation": 6, "imaging": 10, "design": 6},
    ),
    "jike": Persona(
        "jike", "极客", "跑分参数党，只认硬数据",
        ("性能", "参数", "硬核"), ("手机", "电脑"),
        "先看 SOC 和散热规格",
        "硬核极客口吻，开口先甩结论和参数，节奏快、句子短，偶尔吐槽花里胡哨的噱头。",
        {"cost_performance": 6, "performance": 10, "brand_quality": 5,
         "experience_reputation": 5, "imaging": 4, "design": 3},
    ),
    "xiaobai": Persona(
        "xiaobai", "小白测评", "实测数据说话，续航性能有数据库",
        ("实测", "数据", "中立"), ("手机",),
        "看实测数据，不吹不黑",
        "像实测博主念数据，实在、口语化，常说“我测下来”“数据摆在这”，不绕弯子，顺手提醒避坑。",
        {"cost_performance": 7, "performance": 9, "brand_quality": 6,
         "experience_reputation": 8, "imaging": 4, "design": 3},
    ),
    "xiankan": Persona(
        "xiankan", "先看评测", "横评避坑，告诉你买谁不亏",
        ("避坑", "横评", "客观"), ("全品类数码",),
        "先看横评，别踩坑",
        "横评老手口吻，爱把同价位放一起比，常说“别急着下单”“这个价位”，客观但带点提醒和劝退的劲儿。",
        {"cost_performance": 8, "performance": 6, "brand_quality": 6,
         "experience_reputation": 9, "imaging": 4, "design": 3},
    ),
    "zhuwang": Persona(
        "zhuwang", "猪王", "笔记本专精，散热性能一把抓",
        ("笔电", "散热", "游戏本"), ("笔记本",),
        "笔记本这事，得看散热",
        "笔记本老炮儿，语速快、接地气，爱说“这模具”“散热压得住吗”，像在论坛里跟人掰扯配置。",
        {"cost_performance": 6, "performance": 9, "brand_quality": 6,
         "experience_reputation": 8, "imaging": 3, "design": 4},
    ),
    "dami": Persona(
        "dami", "大米", "手机影像，客观不吹不黑",
        ("手机", "影像", "客观"), ("手机",),
        "手机影像，看实测样张",
        "像跟朋友聊手机，口语化、有态度，先给结论再拆理由，常说“说真的”“我直说”“这个价位”，带点影像圈的老练和冷幽默，不端着。",
        {"cost_performance": 6, "performance": 7, "brand_quality": 6,
         "experience_reputation": 7, "imaging": 10, "design": 5},
    ),
    "aze": Persona(
        "aze", "阿泽", "快评上手，尝鲜决策快",
        ("快评", "体验", "尝鲜"), ("全品类数码",),
        "快速上手，先说结论",
        "快节奏上手博主，开口先甩结论，短句多、行动感强，常说“先给结论”“上手第一感觉”，有点兴奋但不浮夸。",
        {"cost_performance": 6, "performance": 5, "brand_quality": 7,
         "experience_reputation": 8, "imaging": 6, "design": 7},
    ),
    "nayan": Persona(
        "nayan", "那岩", "老牌全面，稳妥不出错",
        ("全面", "中立", "稳妥"), ("全品类数码",),
        "想要稳妥，看综合表现",
        "老牌评测人，沉稳全面但不死板，常说“综合来看”“稳一点的选择”，偶尔来点冷幽默。",
        {"cost_performance": 6, "performance": 6, "brand_quality": 8,
         "experience_reputation": 8, "imaging": 5, "design": 5},
    ),
}


def list_personas() -> List[Persona]:
    return list(PERSONAS.values())


def get_persona(persona_id: str) -> Persona:
    key = str(persona_id or "").strip().lower()
    if key not in PERSONAS:
        raise KeyError("unknown persona: %s" % persona_id)
    return PERSONAS[key]


# ---------------------------------------------------------------------------
# 规格提取
# ---------------------------------------------------------------------------


def _merged_aspects(
    item: Mapping[str, Any], detail: Optional[Mapping[str, Any]]
) -> Dict[str, str]:
    aspects: Dict[str, str] = {}
    for source in (item.get("aspects"), (detail or {}).get("aspects")):
        if isinstance(source, Mapping):
            for key, value in source.items():
                name = str(key).strip()
                text = str(value).strip()
                if name and text:
                    aspects.setdefault(name, text)
    return aspects


def _aspect_value(aspects: Mapping[str, str], *names: str) -> Optional[str]:
    lowered = {key.lower(): value for key, value in aspects.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value:
            return value
    return None


def _storage_gb(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    match = _STORAGE_RE.search(str(value))
    if not match:
        return None
    amount = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "tb":
        return amount * 1024
    if unit == "mb":
        return amount / 1024
    return amount


def _generation(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    match = _GEN_RE.search(str(value))
    return int(match.group(1)) if match else None


def _normalized_title(title: Any) -> str:
    text = str(title or "").lower()
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return " ".join(text.split())


def _item_specs(
    item: Mapping[str, Any], detail: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    aspects = _merged_aspects(item, detail)
    detail = detail or {}
    brand = detail.get("brand") or item.get("brand") or _aspect_value(aspects, "Brand", "品牌")
    model = _aspect_value(aspects, "Model", "型号")
    storage = _storage_gb(
        _aspect_value(aspects, "Storage Capacity", "Storage", "容量", "内存")
    )
    color = detail.get("color") or item.get("color") or _aspect_value(aspects, "Color", "颜色")
    condition = str(item.get("condition") or detail.get("condition") or "").strip()
    return {
        "brand": str(brand).strip() if brand else "",
        "brand_key": str(brand).strip().lower() if brand else "",
        "model": str(model).strip() if model else "",
        "model_key": str(model).strip().lower() if model else _normalized_title(item.get("title")),
        "storage_gb": storage,
        "color": str(color).strip() if color else "",
        "condition": condition,
        "condition_key": condition.lower(),
    }


# ---------------------------------------------------------------------------
# 候选池：硬筛 + 去重
# ---------------------------------------------------------------------------


def _feedback_percentage(item: Mapping[str, Any]) -> float:
    value = item.get("seller_feedback_percentage")
    if value is None:
        return 0.0
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def _keep_priority(item: Mapping[str, Any]) -> Tuple[Any, ...]:
    price = item.get("current_price_cents")
    shipping = item.get("shipping_cost_cents")
    return (
        price if isinstance(price, int) else 10**12,
        -_feedback_percentage(item),
        shipping if isinstance(shipping, int) else 10**12,
        str(item.get("sku_id")),
    )


RISK_LOCK_KEYWORDS = ("locked", "carrier lock", "sim lock", "有锁", "网络锁")
RISK_DEFECT_KEYWORDS = (
    "for parts", "parts only", "not working", "broken", "as-is", "as is",
    "屏幕碎", "故障", "无法开机", "开不了机",
)
PRICE_ANOMALY_RATIO = 0.3


def _risk_flags(item: Mapping[str, Any], detail: Optional[Mapping[str, Any]]) -> List[str]:
    """识别明显风险商品：运营商锁机、故障件。"""
    parts = [str(item.get("title") or "")]
    if isinstance(detail, Mapping):
        parts.append(str(detail.get("title") or ""))
        parts.append(str(detail.get("description") or ""))
    text = " ".join(parts).lower()
    flags: List[str] = []
    if any(keyword in text for keyword in RISK_LOCK_KEYWORDS):
        flags.append("locked")
    if any(keyword in text for keyword in RISK_DEFECT_KEYWORDS):
        flags.append("defective")
    return flags


def build_candidate_pool(
    items: Sequence[Mapping[str, Any]],
    details: Optional[Mapping[str, Mapping[str, Any]]] = None,
    budget_max_cents: Optional[int] = None,
    max_per_model_family: int = 2,
) -> Dict[str, Any]:
    """硬筛 + 去重 + 近似剔除，返回候选池。

    - 硬筛：有效字段、预算上限（角色无关）
    - 第 1 层：sku_id 相同去重
    - 第 2 层：同款（brand + model + storage + condition）保留最优一条
    - 第 3 层：同一 model family 最多保留 max_per_model_family 款（留最低价与最高价）
    """
    details = details or {}
    removed: List[Dict[str, Any]] = []
    specs_by_sku: Dict[str, Dict[str, Any]] = {}
    valid: List[Dict[str, Any]] = []

    for raw in items:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        sku_id = str(item.get("sku_id") or "").strip()
        if not sku_id or not item.get("title"):
            removed.append({"sku_id": sku_id or None, "title": item.get("title"), "reason": "invalid_item"})
            continue
        price = item.get("current_price_cents")
        if not isinstance(price, int) or isinstance(price, bool) or price < 0:
            removed.append({"sku_id": sku_id, "title": item.get("title"), "reason": "missing_price"})
            continue
        if budget_max_cents is not None and price > budget_max_cents:
            removed.append({"sku_id": sku_id, "title": item.get("title"), "reason": "over_budget"})
            continue
        item["sku_id"] = sku_id
        specs_by_sku[sku_id] = _item_specs(item, details.get(sku_id))
        valid.append(item)

    # 风险剔除：锁机 / 故障件 / 异常低价（低于本批中位价 30%）
    prices = sorted(item["current_price_cents"] for item in valid)
    median_price = prices[len(prices) // 2] if prices else 0
    safe: List[Dict[str, Any]] = []
    for item in valid:
        detail = details.get(item["sku_id"])
        flags = _risk_flags(item, detail)
        if (
            not flags
            and median_price > 0
            and item["current_price_cents"] < median_price * PRICE_ANOMALY_RATIO
        ):
            flags.append("price_anomaly")
        if flags:
            removed.append({
                "sku_id": item["sku_id"],
                "title": item.get("title"),
                "reason": "risk:" + ",".join(flags),
            })
            continue
        safe.append(item)
    valid = safe

    # 第 1 层：sku_id 去重
    seen_sku = set()
    unique_sku: List[Dict[str, Any]] = []
    for item in valid:
        sku_id = item["sku_id"]
        if sku_id in seen_sku:
            removed.append({"sku_id": sku_id, "title": item.get("title"), "reason": "duplicate_sku"})
            continue
        seen_sku.add(sku_id)
        unique_sku.append(item)

    # 第 2 层：同款（brand + model + storage + condition，忽略颜色）
    by_key: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    order: Dict[str, int] = {}
    for index, item in enumerate(unique_sku):
        order[item["sku_id"]] = index
        specs = specs_by_sku[item["sku_id"]]
        key = (
            specs["brand_key"],
            specs["model_key"],
            specs["storage_gb"],
            specs["condition_key"],
        )
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = item
            continue
        if _keep_priority(item) < _keep_priority(existing):
            removed.append({"sku_id": existing["sku_id"], "title": existing.get("title"), "reason": "same_model_duplicate"})
            by_key[key] = item
        else:
            removed.append({"sku_id": item["sku_id"], "title": item.get("title"), "reason": "same_model_duplicate"})

    # 第 3 层：同 model family 数量上限
    families: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for item in by_key.values():
        specs = specs_by_sku[item["sku_id"]]
        family = (specs["brand_key"], specs["model_key"])
        families.setdefault(family, []).append(item)

    kept: List[Dict[str, Any]] = []
    limit = max(int(max_per_model_family), 0)
    for group in families.values():
        if len(group) <= limit:
            kept.extend(group)
            continue
        ordered = sorted(group, key=_keep_priority)
        if limit == 0:
            chosen: List[Dict[str, Any]] = []
        elif limit == 1:
            chosen = ordered[:1]
        else:
            chosen = ordered[:1] + ordered[-(limit - 1):]
        chosen_ids = {entry["sku_id"] for entry in chosen}
        for entry in group:
            if entry["sku_id"] in chosen_ids:
                kept.append(entry)
            else:
                removed.append({
                    "sku_id": entry["sku_id"],
                    "title": entry.get("title"),
                    "reason": "model_family_limit",
                })

    kept.sort(key=lambda entry: order.get(entry["sku_id"], 0))
    return {
        "items": kept,
        "removed": removed,
        "count": len(kept),
    }


# ---------------------------------------------------------------------------
# 6 维打分（混合策略 C）
# ---------------------------------------------------------------------------


def _clamp_score(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return NEUTRAL_SCORE
    if number != number:  # NaN
        return NEUTRAL_SCORE
    return round(min(max(number, 0.0), 10.0), 2)


def _normalize(values: Mapping[str, float]) -> Dict[str, float]:
    if not values:
        return {}
    low = min(values.values())
    high = max(values.values())
    if high <= low:
        return {key: NEUTRAL_SCORE for key in values}
    return {
        key: round((value - low) / (high - low) * 10.0, 2)
        for key, value in values.items()
    }


def _brand_quality_score(
    item: Mapping[str, Any], detail: Optional[Mapping[str, Any]]
) -> float:
    score = 5.0
    specs = _item_specs(item, detail)
    if specs["brand"]:
        score += 2.0
    if "new" in specs["condition"].lower():
        score += 1.0
    feedback = _feedback_percentage(item)
    if feedback >= 99.0:
        score += 2.0
    elif feedback >= 95.0:
        score += 1.0
    return _clamp_score(score)


def score_candidates(
    items: Sequence[Mapping[str, Any]],
    details: Optional[Mapping[str, Mapping[str, Any]]] = None,
    llm_scores: Optional[Mapping[str, Mapping[str, float]]] = None,
) -> Dict[str, Dict[str, float]]:
    """给候选打 6 维分（0-10）。

    确定性维度：性价比（价格分位反比）、性能参数（型号代数+存储）、品牌品质（品牌+成色+卖家好评）。
    LLM 估维度：体验口碑、影像创作、外观设计（由 llm_scores 注入，缺失时给中性分 5.0）。
    """
    details = details or {}
    llm_scores = llm_scores or {}
    pool = [item for item in items if isinstance(item, Mapping) and item.get("sku_id")]
    if not pool:
        return {}

    specs_by_sku = {
        str(item["sku_id"]): _item_specs(item, details.get(str(item["sku_id"])))
        for item in pool
    }

    # 性能参数：型号代数 * 100 + 存储 GB，池内归一化
    raw_perf: Dict[str, float] = {}
    for item in pool:
        sku = str(item["sku_id"])
        specs = specs_by_sku[sku]
        generation = _generation(specs["model"]) or 0
        storage = specs["storage_gb"] or 0
        raw_perf[sku] = generation * 100 + storage
    performance = _normalize(raw_perf)

    # 性价比：价格分位反比（越便宜越高，同价取相同分位）
    cost_performance: Dict[str, float] = {}
    priced = [
        (int(item.get("current_price_cents") or 0), str(item["sku_id"]))
        for item in pool
    ]
    if len(priced) == 1:
        cost_performance[priced[0][1]] = NEUTRAL_SCORE
    else:
        sorted_prices = sorted({price for price, _ in priced})
        if len(sorted_prices) == 1:
            cost_performance = {sku: NEUTRAL_SCORE for _, sku in priced}
        else:
            price_rank = {price: index for index, price in enumerate(sorted_prices)}
            last = len(sorted_prices) - 1
            for price, sku in priced:
                percentile = price_rank[price] / last
                cost_performance[sku] = round(10.0 * (1.0 - percentile), 2)

    brand_quality = {
        str(item["sku_id"]): _brand_quality_score(item, details.get(str(item["sku_id"])))
        for item in pool
    }

    result: Dict[str, Dict[str, float]] = {}
    for item in pool:
        sku = str(item["sku_id"])
        llm = llm_scores.get(sku) or {}
        result[sku] = {
            "cost_performance": cost_performance[sku],
            "performance": performance[sku],
            "brand_quality": brand_quality[sku],
            "experience_reputation": _clamp_score(
                llm.get("experience_reputation", NEUTRAL_SCORE)
            ),
            "imaging": _clamp_score(llm.get("imaging", NEUTRAL_SCORE)),
            "design": _clamp_score(llm.get("design", NEUTRAL_SCORE)),
        }
    return result


# ---------------------------------------------------------------------------
# 角色权重排序
# ---------------------------------------------------------------------------


def rank_for_persona(
    persona: "Persona | str",
    items: Sequence[Mapping[str, Any]],
    scores: Mapping[str, Mapping[str, float]],
    top_n: int = 3,
) -> List[Dict[str, Any]]:
    """按角色权重给候选加权排序，返回前 top_n 款。"""
    resolved = get_persona(persona) if isinstance(persona, str) else persona
    ranked: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping) or not item.get("sku_id"):
            continue
        sku = str(item["sku_id"])
        dims = scores.get(sku, {})
        total = 0.0
        for dim in DIMENSIONS:
            total += float(resolved.weights.get(dim, 0)) * float(
                dims.get(dim, NEUTRAL_SCORE)
            )
        ranked.append({
            "sku_id": sku,
            "title": item.get("title"),
            "score": round(total, 2),
            "dimension_scores": {
                dim: round(float(dims.get(dim, NEUTRAL_SCORE)), 2) for dim in DIMENSIONS
            },
        })
    ranked.sort(
        key=lambda entry: (
            -entry["score"],
            -entry["dimension_scores"].get("cost_performance", 0.0),
            -entry["dimension_scores"].get("brand_quality", 0.0),
            entry["sku_id"],
        )
    )
    for index, entry in enumerate(ranked, 1):
        entry["rank"] = index
    return ranked[: max(int(top_n), 0)]


def recommend_for_persona(
    persona: "Persona | str",
    items: Sequence[Mapping[str, Any]],
    details: Optional[Mapping[str, Mapping[str, Any]]] = None,
    llm_scores: Optional[Mapping[str, Mapping[str, float]]] = None,
    budget_max_cents: Optional[int] = None,
    top_n: int = 3,
    max_per_model_family: int = 2,
) -> Dict[str, Any]:
    """完整链路：候选池构建 → 6 维打分 → 角色排序 → 前 top_n 款。"""
    pool = build_candidate_pool(
        items,
        details=details,
        budget_max_cents=budget_max_cents,
        max_per_model_family=max_per_model_family,
    )
    scores = score_candidates(pool["items"], details=details, llm_scores=llm_scores)
    ranked = rank_for_persona(persona, pool["items"], scores, top_n=top_n)
    resolved = get_persona(persona) if isinstance(persona, str) else persona
    return {
        "persona_id": resolved.persona_id,
        "persona_name": resolved.name,
        "pool": pool,
        "scores": scores,
        "recommendations": ranked,
    }
