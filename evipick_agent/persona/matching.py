"""角色匹配：用户画像信号 → 决策倾向分 → 10 个角色打分 → Top 5（含风格覆盖）。

阶段 4/5 定稿逻辑：
- 用户画像 = 6 维决策倾向分（与角色权重同一套维度）+ 品类 + 价格敏感度 + 历史选角
- 行为/文本/偏好 → 倾向加分（30/90 天时间衰减、单维封顶 10、同种行为最多累积 3 次）
- 匹配：余弦相似度 + 品类 / 价格敏感度 / 历史角色调整
- Top 5 应用风格覆盖：至少覆盖 3 种不同主导倾向
- 匹配理由仅内部记录（调试/AB），不作为前端展示字段
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from .ranking import (
    DIMENSIONS,
    PERSONAS,
    Persona,
    list_personas,
)

TENDENCY_DIMENSIONS: Tuple[str, ...] = DIMENSIONS
MAX_TENDENCY = 10.0
MAX_REPEAT_EVENTS = 3
KEYWORD_STEP = 2.0
TAG_STEP = 5.0

CATEGORY_MATCH_BONUS = 0.15
CATEGORY_GENERAL_BONUS = 0.05
CATEGORY_MISMATCH_PENALTY = 0.05
PRICE_HIGH_BONUS = 0.10
PRICE_LOW_BONUS = 0.05
HISTORY_PERSONA_BONUS = 0.30

GENERAL_CATEGORY = "全品类数码"

# 关键词 → 决策倾向维度（每个命中 +2）
KEYWORD_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("cost_performance", ("划算", "便宜", "性价比", "值不值", "省钱", "低价", "折扣", "实惠")),
    ("performance", ("性能", "跑分", "参数", "soc", "芯片", "散热", "帧率", "cpu", "gpu", "内存")),
    ("brand_quality", ("大牌", "品牌", "品质", "做工", "品控", "售后", "自营")),
    ("experience_reputation", ("口碑", "好评", "差评", "体验", "翻车", "避坑", "靠谱", "评测", "真实使用")),
    ("imaging", ("拍照", "影像", "视频", "相机", "画质", "镜头", "摄像", "摄影")),
    ("design", ("好看", "颜值", "设计", "手感", "外观", "轻薄")),
)

# 品类关键词（3C）
CATEGORY_KEYWORDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("手机", ("手机", "iphone", "安卓", "华为", "小米", "三星", "galaxy", "pixel", "红米")),
    ("笔记本", ("笔记本", "笔电", "laptop", "macbook", "游戏本", "轻薄本")),
    ("相机", ("相机", "单反", "微单", "摄像机", "运动相机", "gopro")),
    ("耳机", ("耳机", "降噪", "airpods", "头戴")),
    ("平板", ("平板", "ipad", "tablet")),
    ("机械键盘", ("机械键盘", "键盘")),
    ("扫地机器人", ("扫地机器人", "扫地机")),
    ("咖啡机", ("咖啡机",)),
)

# 用户还没选偏好标签时，用品类 + 价格敏感度生成默认倾向向量，避免所有角色同分。
CATEGORY_DEFAULT_TENDENCY: Dict[str, Dict[str, float]] = {
    "手机": {"imaging": 4, "performance": 4, "cost_performance": 3},
    "笔记本": {"performance": 4, "brand_quality": 3, "cost_performance": 3},
    "相机": {"imaging": 5, "brand_quality": 3},
    "耳机": {"experience_reputation": 4, "cost_performance": 3, "brand_quality": 3},
    "平板": {"cost_performance": 4, "experience_reputation": 3},
    "机械键盘": {"cost_performance": 4, "experience_reputation": 3, "design": 2},
    "扫地机器人": {"experience_reputation": 4, "cost_performance": 3},
    "咖啡机": {"experience_reputation": 4, "brand_quality": 3},
}
DEFAULT_TENDENCY: Dict[str, float] = {
    "cost_performance": 3,
    "performance": 2,
    "brand_quality": 2,
    "experience_reputation": 3,
    "imaging": 2,
    "design": 2,
}

# 新用户标签 → 倾向维度（每个选中 +5）
TAG_MAP: Dict[str, str] = {
    "划算": "cost_performance",
    "性价比": "cost_performance",
    "便宜": "cost_performance",
    "好用": "experience_reputation",
    "体验": "experience_reputation",
    "不翻车": "experience_reputation",
    "避坑": "experience_reputation",
    "口碑": "experience_reputation",
    "参数": "performance",
    "参数性能": "performance",
    "性能": "performance",
    "拍照": "imaging",
    "影像": "imaging",
    "颜值": "design",
    "设计": "design",
    "外观": "design",
    "大牌": "brand_quality",
    "品质": "brand_quality",
    "品牌": "brand_quality",
}

# 行为类型 → 基础加分
EVENT_WEIGHTS: Dict[str, float] = {
    "favorite": 3.0,
    "like": 2.0,
    "followup": 2.0,
    "select_persona": 3.0,
    "preference": 5.0,
    "view": 1.0,
}

BUDGET_THRESHOLDS_CENTS: Dict[str, Tuple[int, int]] = {
    "手机": (150000, 450000),
    "笔记本": (400000, 800000),
    "相机": (300000, 800000),
    "耳机": (50000, 150000),
    "平板": (200000, 500000),
}
DEFAULT_BUDGET_THRESHOLDS = (100000, 300000)

# 冷启动：需求模糊时最多问 2 题
COLD_START_QUESTIONS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "focus",
        "question": "买东西你更看重？",
        "options": (
            {"label": "划算", "subtitle": "先把价格卡住", "dimension": "cost_performance"},
            {"label": "好用", "subtitle": "顺手、少折腾", "dimension": "experience_reputation"},
            {"label": "参数性能", "subtitle": "看配置和硬指标", "dimension": "performance"},
            {"label": "不翻车", "subtitle": "看真实口碑和避坑", "dimension": "experience_reputation"},
            {"label": "拍照", "subtitle": "影像优先，拍得好看", "dimension": "imaging"},
        ),
    },
    {
        "id": "budget",
        "question": "预算大概？",
        "options": (
            {"label": "千元内", "subtitle": "先把性价比拉满", "price_sensitivity": "high"},
            {"label": "1-3千", "subtitle": "主流价位够用", "price_sensitivity": "medium"},
            {"label": "3-5千", "subtitle": "中高端档位", "price_sensitivity": "medium"},
            {"label": "5千以上", "subtitle": "预算比较充足", "price_sensitivity": "low"},
        ),
    },
)


@dataclass
class UserProfile:
    tendency: Dict[str, float] = field(default_factory=dict)
    category: Optional[str] = None
    price_sensitivity: Optional[str] = None  # high / medium / low
    selected_persona_id: Optional[str] = None
    category_scores: Dict[str, float] = field(default_factory=dict)


def _normalized_tendency(raw: Optional[Mapping[str, Any]]) -> Dict[str, float]:
    result: Dict[str, float] = {}
    source = raw or {}
    for dim in TENDENCY_DIMENSIONS:
        try:
            value = float(source.get(dim, 0.0) or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if value != value:  # NaN
            value = 0.0
        result[dim] = round(min(max(value, 0.0), MAX_TENDENCY), 2)
    return result


def dominant_dimension(persona: Persona) -> str:
    return max(TENDENCY_DIMENSIONS, key=lambda dim: float(persona.weights.get(dim, 0.0)))


def extract_tendency(text: Any) -> Dict[str, float]:
    """从文本提取决策倾向加分（每个关键词命中 +2，单维封顶 10）。"""
    content = str(text or "").lower()
    result = {dim: 0.0 for dim in TENDENCY_DIMENSIONS}
    if not content:
        return result
    for dim, keywords in KEYWORD_RULES:
        for keyword in keywords:
            if keyword in content:
                result[dim] = min(result[dim] + KEYWORD_STEP, MAX_TENDENCY)
    return result


def detect_category(text: Any) -> Optional[str]:
    content = str(text or "").lower()
    if not content:
        return None
    for category, keywords in CATEGORY_KEYWORDS:
        for keyword in keywords:
            if keyword in content:
                return category
    return None


def infer_price_sensitivity(budget_cents: Optional[int], category: Optional[str]) -> Optional[str]:
    if budget_cents is None:
        return None
    low, high = BUDGET_THRESHOLDS_CENTS.get(category or "", DEFAULT_BUDGET_THRESHOLDS)
    if budget_cents <= low:
        return "high"
    if budget_cents <= high:
        return "medium"
    return "low"


def _time_decay(days_ago: Any) -> float:
    try:
        days = float(days_ago or 0)
    except (TypeError, ValueError):
        days = 0.0
    if days <= 30:
        return 1.0
    if days <= 90:
        return 0.5
    return 0.0


def _clamp_add(current: float, delta: float) -> float:
    return round(min(max(current + delta, 0.0), MAX_TENDENCY), 2)


def apply_text(profile: UserProfile, text: Any) -> UserProfile:
    """把当次需求文本的偏好词与品类写入画像（即时信号，不衰减）。"""
    extracted = extract_tendency(text)
    for dim, value in extracted.items():
        if value > 0:
            profile.tendency[dim] = _clamp_add(profile.tendency.get(dim, 0.0), value)
    if not profile.category:
        profile.category = detect_category(text)
    return profile


def apply_tag_selection(profile: UserProfile, tags: Iterable[str]) -> UserProfile:
    """新用户选标签：每个命中标签给对应维度 +5。"""
    for tag in tags:
        dimension = TAG_MAP.get(str(tag or "").strip())
        if dimension:
            profile.tendency[dimension] = _clamp_add(
                profile.tendency.get(dimension, 0.0), TAG_STEP
            )
    return profile


def apply_events(
    profile: UserProfile, events: Sequence[Mapping[str, Any]]
) -> UserProfile:
    """按行为事件累积画像。

    事件字段：
      type: view / favorite / like / followup / select_persona / preference
      text: 行为文本（可选）
      persona_id: 相关角色（收藏/点赞某角色推荐、历史选角）
      dimension: 偏好维度（preference 事件）
      category: 浏览品类（view 事件）
      days_ago: 距今天数（>30 天减半，>90 天忽略）
    """
    tendency = _normalized_tendency(profile.tendency)
    category_scores = dict(profile.category_scores)
    counts: Dict[Tuple[str, str], int] = {}
    for event in events or []:
        if not isinstance(event, Mapping):
            continue
        event_type = str(event.get("type") or "").strip().lower()
        weight = EVENT_WEIGHTS.get(event_type)
        if weight is None:
            continue
        factor = _time_decay(event.get("days_ago", 0))
        if factor <= 0:
            continue

        if event_type == "view":
            category = str(event.get("category") or "").strip() or detect_category(
                event.get("text") or ""
            )
            if category:
                key = (event_type, category)
                if counts.get(key, 0) < MAX_REPEAT_EVENTS:
                    counts[key] = counts.get(key, 0) + 1
                    category_scores[category] = _clamp_add(
                        category_scores.get(category, 0.0), weight * factor
                    )
            continue

        deltas: Dict[str, float] = {}
        dimension = str(event.get("dimension") or "").strip()
        persona_id = str(event.get("persona_id") or "").strip().lower()
        if event_type == "preference" and dimension in TENDENCY_DIMENSIONS:
            deltas[dimension] = weight
        elif persona_id in PERSONAS:
            persona = PERSONAS[persona_id]
            deltas[dominant_dimension(persona)] = weight
            if event_type == "select_persona":
                profile.selected_persona_id = persona_id
        else:
            text_scores = extract_tendency(event.get("text") or "")
            for dim, value in text_scores.items():
                if value > 0:
                    deltas[dim] = value

        for dim, amount in deltas.items():
            key = (event_type, dim)
            if counts.get(key, 0) >= MAX_REPEAT_EVENTS:
                continue
            counts[key] = counts.get(key, 0) + 1
            tendency[dim] = _clamp_add(tendency.get(dim, 0.0), amount * factor)

    profile.tendency = tendency
    profile.category_scores = category_scores
    if not profile.category and category_scores:
        profile.category = max(category_scores, key=lambda name: category_scores[name])
    return profile


def needs_cold_start_questions(profile: UserProfile, text: Any = "") -> bool:
    """新用户没选标签且需求模糊（无倾向词、无明确品类/预算）时，需要弹 1-2 题兜底。"""
    tendency = _normalized_tendency(profile.tendency)
    text_tendency = extract_tendency(text)
    has_tendency = any(value > 0 for value in tendency.values()) or any(
        value > 0 for value in text_tendency.values()
    )
    if has_tendency:
        return False
    has_category = bool(profile.category or detect_category(text))
    has_budget = profile.price_sensitivity is not None
    if has_category and has_budget:
        return False
    if profile.selected_persona_id:
        return False
    return True


def _default_tendency(profile: UserProfile) -> Dict[str, float]:
    """无显式偏好时按品类和价格敏感度给出默认打分向量。"""
    base = dict(CATEGORY_DEFAULT_TENDENCY.get(profile.category or "", DEFAULT_TENDENCY))
    if profile.price_sensitivity == "high":
        base["cost_performance"] = base.get("cost_performance", 0.0) + 2
    elif profile.price_sensitivity == "low":
        base["brand_quality"] = base.get("brand_quality", 0.0) + 2
    elif profile.price_sensitivity == "medium":
        base["experience_reputation"] = base.get("experience_reputation", 0.0) + 1
    return base


def _role_reasons(
    persona: Persona,
    tendency: Mapping[str, float],
    role_vector: Sequence[float],
) -> List[str]:
    """内部匹配理由：用户高分维度中，角色同样高权的维度。"""
    candidates = [
        (tendency[dim] * role_vector[index], dim)
        for index, dim in enumerate(TENDENCY_DIMENSIONS)
        if tendency[dim] > 0 and role_vector[index] > 0
    ]
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [dim for score, dim in candidates[:2] if score > 0]


def match_personas(
    profile: UserProfile,
    top_n: int = 5,
    min_dominant_coverage: int = 3,
) -> List[Dict[str, Any]]:
    """按用户画像给 10 个角色打分，返回 Top N（默认 5，带风格覆盖）。"""
    tendency = _normalized_tendency(profile.tendency)
    user_vector = [tendency[dim] for dim in TENDENCY_DIMENSIONS]
    user_norm = math.sqrt(sum(value * value for value in user_vector))
    using_default = user_norm == 0
    if using_default:
        tendency = _normalized_tendency(_default_tendency(profile))
        user_vector = [tendency[dim] for dim in TENDENCY_DIMENSIONS]
        user_norm = math.sqrt(sum(value * value for value in user_vector))

    scored: List[Dict[str, Any]] = []
    for persona in list_personas():
        role_vector = [float(persona.weights.get(dim, 0.0)) for dim in TENDENCY_DIMENSIONS]
        role_norm = math.sqrt(sum(value * value for value in role_vector)) or 1.0
        if user_norm > 0:
            cosine = sum(
                user * role for user, role in zip(user_vector, role_vector)
            ) / (user_norm * role_norm)
        else:
            cosine = 0.0
        score = cosine
        reasons: List[str] = []

        if profile.category:
            if profile.category in persona.categories:
                score += CATEGORY_MATCH_BONUS
                reasons.append("品类匹配:%s" % profile.category)
            elif GENERAL_CATEGORY in persona.categories:
                score += CATEGORY_GENERAL_BONUS
            else:
                score -= CATEGORY_MISMATCH_PENALTY

        cost_weight = float(persona.weights.get("cost_performance", 0.0))
        if profile.price_sensitivity == "high" and cost_weight >= 8:
            score += PRICE_HIGH_BONUS
            reasons.append("价格敏感度高")
        elif profile.price_sensitivity == "low" and cost_weight <= 5:
            score += PRICE_LOW_BONUS
            reasons.append("价格敏感度低")

        if profile.selected_persona_id == persona.persona_id:
            score += HISTORY_PERSONA_BONUS
            reasons.append("历史选择过该角色")

        if user_norm > 0 and not using_default:
            reasons.extend("倾向匹配:%s" % dim for dim in _role_reasons(persona, tendency, role_vector))

        scored.append({
            "persona": persona,
            "score": round(score, 4),
            "dominant_dimension": dominant_dimension(persona),
            "match_reasons": reasons,
        })

    scored.sort(key=lambda entry: (-entry["score"], entry["persona"].persona_id))
    limit = max(int(top_n), 0)
    top = list(scored[:limit])
    if limit and min_dominant_coverage > 0 and len(top) == limit:
        top = _ensure_diversity(top, scored, min_dominant_coverage)

    return [
        {
            "persona_id": entry["persona"].persona_id,
            "name": entry["persona"].name,
            "tagline": entry["persona"].tagline,
            "tags": list(entry["persona"].tags),
            "categories": list(entry["persona"].categories),
            "catchphrase": entry["persona"].catchphrase,
            "match_score": entry["score"],
            "dominant_dimension": entry["dominant_dimension"],
            # 内部字段：仅调试/AB 使用，前端不展示
            "match_reasons": entry["match_reasons"],
        }
        for entry in top
    ]


def _ensure_diversity(
    top: List[Dict[str, Any]],
    scored: List[Dict[str, Any]],
    min_coverage: int,
) -> List[Dict[str, Any]]:
    """保证 Top N 至少覆盖 min_coverage 种不同主导倾向（替换排名靠后的同类角色）。"""
    selected = list(top)
    selected_ids = {entry["persona"].persona_id for entry in selected}
    covered = {entry["dominant_dimension"] for entry in selected}
    if len(covered) >= min_coverage:
        return selected
    for candidate in scored:
        if len(covered) >= min_coverage:
            break
        if candidate["persona"].persona_id in selected_ids:
            continue
        if candidate["dominant_dimension"] in covered:
            continue
        for index in range(len(selected) - 1, -1, -1):
            entry = selected[index]
            same_dominant = sum(
                1 for other in selected if other["dominant_dimension"] == entry["dominant_dimension"]
            )
            if same_dominant > 1:
                selected.pop(index)
                selected.append(candidate)
                selected_ids.add(candidate["persona"].persona_id)
                covered = {item["dominant_dimension"] for item in selected}
                break
    selected.sort(key=lambda entry: (-entry["score"], entry["persona"].persona_id))
    return selected
