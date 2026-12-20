"""角色化对话流程：在 ConversationManager 之上编排"选角色 → 角色排序推荐"。

流程（对应 PRD 阶段 4/5/6）：
1. 用户提出需求 → 更新画像（偏好词 / 品类 / 预算）→ 冷启动判断
2. 画像不足 → 弹 1-2 道冷启动问题（不调 Agent）
3. 画像足够 → match_personas 推 Top 5 角色卡片（不展示匹配理由）
4. 用户选 1 个角色 → 以原需求调用底层 Agent 取证 → 按角色权重对候选重排 → 前 3 款
5. 后续对话沿用 active persona；随时可换角色

约束：角色只改排序，不改候选集合和事实；价格/链接仍来自底层证据。
"""
from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import (
    Any,
    Dict,
    List,
    Optional,
)

from ..core.conversation import (
    ConversationManager,
    ConversationResult,
    ConversationSession,
    ConversationTurn,
)
from ..core.evidence import EvidenceStore
from ..core.models import AgentResponse, Intent
from ..runtime.logging_setup import sanitize_text
from .matching import (
    COLD_START_QUESTIONS,
    TAG_MAP,
    UserProfile,
    apply_events,
    apply_tag_selection,
    apply_text,
    infer_price_sensitivity,
    match_personas,
    needs_cold_start_questions,
)
from .ranking import (
    DIMENSION_LABELS,
    get_persona,
    list_personas,
    recommend_for_persona,
)
from ..core.router import extract_budget

_BUDGET_OPTION_LABELS = {
    "千元内": "high",
    "1-3千": "medium",
    "3-5千": "medium",
    "5千以上": "low",
}
_BUDGET_OPTION_HINTS = {
    "千元内": "预算1000元",
    "1-3千": "预算3000元",
    "3-5千": "预算5000元",
    "5千以上": "预算5000元以上",
}
_AUTO_PICK_PHRASES = ("你帮我选", "你选", "随便", "第一个", "第1个", "就第一个")


@dataclass
class PersonaState:
    profile: UserProfile = field(default_factory=UserProfile)
    active_persona_id: Optional[str] = None
    awaiting_selection: bool = False
    awaiting_cold_start: bool = False
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    pending_message: Optional[str] = None
    adjust_features: List[str] = field(default_factory=list)
    excluded_terms: List[str] = field(default_factory=list)
    required_brand: Optional[str] = None


def parse_persona_selection(
    message: str, candidates: List[Dict[str, Any]]
) -> Optional[str]:
    """解析用户选角回复：序号（1-5）、角色名/ID、"你帮我选"。"""
    if not candidates:
        return None
    text = str(message or "").strip()
    if not text:
        return None
    if any(phrase in text for phrase in _AUTO_PICK_PHRASES):
        return str(candidates[0]["persona_id"])
    lowered = text.lower()
    for index, entry in enumerate(candidates, 1):
        if text == str(index) or ("选" + str(index)) in text or ("第%d" % index) in text:
            return str(entry["persona_id"])
    for entry in candidates:
        name = str(entry.get("name") or "")
        persona_id = str(entry.get("persona_id") or "")
        if (name and name in text) or (persona_id and persona_id in lowered):
            return persona_id
    return None


def parse_tag_answers(message: str) -> Dict[str, Any]:
    """解析冷启动回答：标签 → 倾向，预算选项 → 价格敏感度。"""
    text = str(message or "")
    tags = [label for label in TAG_MAP if label in text]
    price_sensitivity = None
    for label, level in _BUDGET_OPTION_LABELS.items():
        if label in text:
            price_sensitivity = level
            break
    return {"tags": tags, "price_sensitivity": price_sensitivity}


def format_cold_start_questions() -> str:
    lines = ["为了给你推荐合适的带货博主，先问两个小问题（直接回复即可）："]
    for index, question in enumerate(COLD_START_QUESTIONS, 1):
        options = " / ".join(option["label"] for option in question["options"])
        lines.append("%d. %s  %s" % (index, question["question"], options))
    return "\n".join(lines)


def cold_start_quick_replies() -> Dict[str, Any]:
    """供前端渲染为选项卡片的冷启动问题结构。"""
    return {
        "kind": "cold_start_questions",
        "questions": [
            {
                "id": question["id"],
                "question": question["question"],
                "multi": question["id"] == "focus",
                "options": [
                    {"label": option["label"], "subtitle": option.get("subtitle", "")}
                    for option in question["options"]
                ],
            }
            for question in COLD_START_QUESTIONS
        ],
    }


def persona_selection_quick_replies(
    candidates: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """供前端渲染为角色卡片的结构，reply 可直接作为用户消息发送。"""
    return {
        "kind": "persona_selection",
        "options": [
            {
                "index": index,
                "persona_id": entry.get("persona_id"),
                "name": entry.get("name"),
                "tagline": entry.get("tagline"),
                "avatar": "/avatars/%s.jpg" % entry.get("persona_id"),
                "catchphrase": entry.get("catchphrase"),
                "tags": list(entry.get("tags") or []),
                "dominant_dimension": entry.get("dominant_dimension"),
                "match_score": entry.get("match_score"),
                "reply": str(index),
            }
            for index, entry in enumerate(candidates, 1)
        ],
    }


def format_persona_cards(candidates: List[Dict[str, Any]]) -> str:
    lines = ["按你的需求，为你挑了这 5 位带货博主（回复序号或名字选择一位）："]
    for index, entry in enumerate(candidates, 1):
        categories = "/".join(entry.get("categories") or [])
        lines.append(
            "%d. %s — %s（擅长：%s）口头禅：%s"
            % (
                index,
                entry.get("name"),
                entry.get("tagline"),
                categories or "全品类",
                entry.get("catchphrase") or "",
            )
        )
    return "\n".join(lines)


_DIMENSION_LABELS = {
    "cost_performance": "性价比",
    "performance": "性能",
    "imaging": "拍照",
    "experience_reputation": "日常体验",
    "brand_quality": "品牌品质",
    "design": "外观设计",
}

_FEATURE_AUDIENCE = {
    "拍照": "爱拍照记录的人",
    "影像": "爱拍照记录的人",
    "性能": "看重流畅和游戏体验的人",
    "续航": "经常在外怕没电的人",
    "降噪": "通勤想安静的人",
    "无线": "不喜欢被线缠着的人",
    "办公": "日常办公的人",
    "便携": "经常带出门的人",
    "轻薄": "经常带出门的人",
    "游戏": "常打游戏的人",
    "静音": "在办公室或宿舍用的人",
    "追剧": "爱追剧的人",
    "学习": "学生党或备考的人",
    "旅行": "出门旅行的人",
    "入门": "刚入门的人",
    "通勤": "每天通勤的人",
    "浅色": "喜欢浅色系的人",
    "矮轴": "想要轻薄手感的人",
}


def _short_model_name(title: Any) -> str:
    text = str(title or "").strip()
    if not text:
        return "这款"
    short = re.sub(r"\s+\d+\s*(?:GB|TB)\b.*$", "", text, flags=re.IGNORECASE).strip()
    short = re.sub(r"\s*(?:标准版|官方标配|全新|国行)\s*$", "", short).strip()
    return short or text


def _money_text(cents: Any, currency: Any) -> str:
    if not isinstance(cents, int) or isinstance(cents, bool) or cents < 0:
        return "价格待确认"
    code = str(currency or "USD").upper()
    amount = cents / 100.0
    number = "%d" % amount if float(amount).is_integer() else ("%.2f" % amount).rstrip("0").rstrip(".")
    formats = {
        "CNY": "%s 元",
        "USD": "$%s",
        "EUR": "€%s",
        "GBP": "£%s",
        "HKD": "HK$%s",
        "JPY": "%s 日元",
    }
    return formats.get(code, "%s %s" % (code, number)) % number


def _item_features(item: Dict[str, Any]) -> List[str]:
    raw = item.get("features")
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(feature).strip() for feature in raw if str(feature).strip()][:3]


def _advantage_text(item: Dict[str, Any], dominant: str) -> str:
    features = _item_features(item)
    if len(features) >= 2:
        return "%s和%s" % (features[0], features[1])
    if features:
        return features[0]
    return _DIMENSION_LABELS.get(dominant, "综合表现")


def _audience_text(item: Dict[str, Any], dominant: str) -> str:
    features = _item_features(item)
    if not features:
        return "想要%s稳妥一点的人" % _DIMENSION_LABELS.get(dominant, "综合体验")
    if len(features) >= 2:
        if set(features[:2]) == {"拍照", "性能"}:
            return "对综合体验有要求的人"
        parts = [
            _FEATURE_AUDIENCE.get(feature, "看重%s" % feature).removesuffix("的人")
            for feature in features[:2]
        ]
        return "%s的人" % "、".join(parts)
    return _FEATURE_AUDIENCE.get(features[0], "看重%s的人" % features[0])


def _price_gap(top: Dict[str, Any], other: Dict[str, Any]) -> Optional[int]:
    top_cents = top.get("current_price_cents")
    other_cents = other.get("current_price_cents")
    for value in (top_cents, other_cents):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
    top_currency = str(top.get("currency") or "USD").upper()
    other_currency = str(other.get("currency") or "USD").upper()
    if top_currency != other_currency or top_cents <= other_cents:
        return None
    return top_cents - other_cents


def _natural_persona_answer(persona: Any, ranked_recs: List[Dict[str, Any]]) -> str:
    """离线/无 LLM 场景下，用角色口吻把推荐结果说成人话。"""
    if not ranked_recs:
        return ""
    weights = dict(getattr(persona, "weights", {}) or {})
    dominant = max(weights, key=lambda dim: float(weights.get(dim, 0.0))) if weights else ""
    picked = ranked_recs[:3]
    top = picked[0]
    top_name = _short_model_name(top.get("title"))
    lead = {1: "我优先推荐", 2: "这两款里我优先推荐"}.get(len(picked), "这三款里我优先推荐")
    sentences = [
        "%s %s，%s，核心优势是%s，适合%s。"
        % (
            lead,
            top_name,
            _money_text(top.get("current_price_cents"), top.get("currency")),
            _advantage_text(top, dominant),
            _audience_text(top, dominant),
        )
    ]
    for index, rec in enumerate(picked[1:]):
        name = _short_model_name(rec.get("title"))
        price = _money_text(rec.get("current_price_cents"), rec.get("currency"))
        gap = _price_gap(top, rec)
        saving = "，比%s省%s" % (top_name, _money_text(gap, rec.get("currency"))) if gap else ""
        prefix = "另一个备选是" if index == 0 else "第三款备选是"
        sentences.append(
            "%s %s，%s%s，核心优势是%s，适合%s。"
            % (
                prefix,
                name,
                price,
                saving,
                _advantage_text(rec, dominant),
                _audience_text(rec, dominant),
            )
        )
    catchphrase = str(getattr(persona, "catchphrase", "") or "").strip()
    if catchphrase:
        sentences.insert(0, "%s。" % catchphrase)
    return "".join(sentences)


_FOLLOWUP_OPENERS = {
    "jike": "先给结论：",
    "dami": "说真的，",
    "xiaobai": "按我看到的商品数据说，",
    "xiankan": "别急着下单，",
    "laoluo": "我跟你说，",
    "hetongxue": "我自己的感觉是，",
    "tim": "从画面和创作角度看，",
    "zhuwang": "这价位得看配置，",
    "aze": "先给结论，",
    "nayan": "综合来看，",
}
_PRICE_DOWN_RE = re.compile(r"(便宜|降价|太贵|贵了|省钱|预算低|低一点|少一点|划算点)")
_MORE_RE = re.compile(r"(还有其他|还有别的|还有吗|换一款|换个款|再来一款|更多款)")
_COMPARE_RE = re.compile(r"(对比|比一下|比一比|比呢|哪个好|怎么选|区别|差别|和.{1,12}比)")
_ATTR_RE = re.compile(r"(续航|电池|拍照|影像|相机|镜头|降噪|音质|音效|佩戴|舒适|性能|处理器|芯片|屏幕|高刷|轻薄|便携|重量|颜值|外观)")
_ATTR_PATTERNS = (
    ("续航", ("续航", "电池")),
    ("拍照", ("拍照", "影像", "相机", "镜头")),
    ("降噪", ("降噪",)),
    ("音质", ("音质", "音效", "hifi")),
    ("佩戴", ("佩戴", "舒适", "入耳", "半入耳")),
    ("性能", ("性能", "处理器", "芯片", "游戏")),
    ("屏幕", ("屏幕", "高刷", "显示")),
    ("便携", ("轻薄", "便携", "重量", "小巧")),
    ("外观", ("外观", "颜值", "设计")),
)
_NEW_REQUEST_RE = re.compile(r"(换成|改买|想买|要买|买个|买台|买一部|重新选|有没有.*推荐)")


def _dominant_dimension(persona: Any) -> str:
    weights = dict(getattr(persona, "weights", {}) or {})
    return max(weights, key=lambda dim: float(weights.get(dim, 0.0))) if weights else ""


def _mentioned_indexes(text: str, count: int) -> List[int]:
    mapping = {"一": 0, "1": 0, "二": 1, "2": 1, "三": 2, "3": 2}
    result: List[int] = []
    for match in re.finditer(r"第([一二三123])", text):
        index = mapping.get(match.group(1))
        if index is not None and index < count and index not in result:
            result.append(index)
    return result


def _price_down_answer(persona: Any, recs: List[Dict[str, Any]]) -> str:
    opener = _FOLLOWUP_OPENERS.get(getattr(persona, "persona_id", ""), "")
    top = recs[0]
    top_cents = top.get("current_price_cents")
    cheaper = [
        rec
        for rec in recs[1:]
        if isinstance(rec.get("current_price_cents"), int)
        and not isinstance(rec.get("current_price_cents"), bool)
        and isinstance(top_cents, int)
        and not isinstance(top_cents, bool)
        and rec["current_price_cents"] < top_cents
    ]
    if not cheaper:
        return "%s%s %s 已经是这几款里最低的了，再往下没查到更合适的；预算确实卡得紧，可以把要求放宽一点再告诉我。" % (
            opener,
            _short_model_name(top.get("title")),
            _money_text(top_cents, top.get("currency")),
        )
    best = min(cheaper, key=lambda rec: rec.get("current_price_cents") or 0)
    gap = _price_gap(top, best)
    saving = (
        "，比%s省%s"
        % (_short_model_name(top.get("title")), _money_text(gap, best.get("currency")))
        if gap
        else ""
    )
    dominant = _dominant_dimension(persona)
    return "%s想再省一点可以看 %s，%s%s，核心优势是%s，适合%s。" % (
        opener,
        _short_model_name(best.get("title")),
        _money_text(best.get("current_price_cents"), best.get("currency")),
        saving,
        _advantage_text(best, dominant),
        _audience_text(best, dominant),
    )


def _more_answer(persona: Any, recs: List[Dict[str, Any]]) -> str:
    opener = _FOLLOWUP_OPENERS.get(getattr(persona, "persona_id", ""), "")
    titles = "、".join(_short_model_name(rec.get("title")) for rec in recs[:3])
    return "%s目前按你的条件筛出来的就是这几款：%s，暂时没有更多可替换的了；想换方向的话，直接告诉我预算或品类就行。" % (
        opener,
        titles,
    )


def _compare_answer(persona: Any, recs: List[Dict[str, Any]], text: str) -> str:
    opener = _FOLLOWUP_OPENERS.get(getattr(persona, "persona_id", ""), "")
    if len(recs) < 2:
        return "%s目前只筛出一款，没得对比；想看看别的方向可以告诉我预算或品类。" % opener
    indexes = _mentioned_indexes(text, len(recs))
    if len(indexes) >= 2:
        first, second = indexes[0], indexes[1]
    elif len(indexes) == 1:
        first = indexes[0]
        second = next(index for index in range(len(recs)) if index != first)
    else:
        first, second = 0, 1
    a, b = recs[first], recs[second]
    a_name, b_name = _short_model_name(a.get("title")), _short_model_name(b.get("title"))
    a_cents, b_cents = a.get("current_price_cents"), b.get("current_price_cents")
    dominant = _dominant_dimension(persona)
    details = []
    if (
        isinstance(a_cents, int)
        and isinstance(b_cents, int)
        and not isinstance(a_cents, bool)
        and not isinstance(b_cents, bool)
        and str(a.get("currency") or "USD").upper() == str(b.get("currency") or "USD").upper()
        and a_cents != b_cents
    ):
        details.append(
            "%s 和 %s 差 %s"
            % (a_name, b_name, _money_text(abs(a_cents - b_cents), a.get("currency")))
        )
    details.append(
        "%s 核心优势是%s，%s 是%s"
        % (a_name, _advantage_text(a, dominant), b_name, _advantage_text(b, dominant))
    )
    preferred_index = min(first, second)
    preferred = recs[preferred_index]
    preferred_name = _short_model_name(preferred.get("title"))
    return "%s%s。按我的排序更偏向 %s；预算优先的话就挑更便宜的那款。" % (
        opener,
        "；".join(details),
        preferred_name,
    )


def _attribute_answer(persona: Any, recs: List[Dict[str, Any]], text: str) -> str:
    opener = _FOLLOWUP_OPENERS.get(getattr(persona, "persona_id", ""), "")
    target_index = 0
    indexes = _mentioned_indexes(text, len(recs))
    if indexes:
        target_index = indexes[0]
    elif "最便宜" in text or "最低价" in text:
        priced = [
            (index, rec.get("current_price_cents"))
            for index, rec in enumerate(recs)
            if isinstance(rec.get("current_price_cents"), int)
            and not isinstance(rec.get("current_price_cents"), bool)
        ]
        if priced:
            target_index = min(priced, key=lambda pair: pair[1])[0]
    elif "最贵" in text:
        priced = [
            (index, rec.get("current_price_cents"))
            for index, rec in enumerate(recs)
            if isinstance(rec.get("current_price_cents"), int)
            and not isinstance(rec.get("current_price_cents"), bool)
        ]
        if priced:
            target_index = max(priced, key=lambda pair: pair[1])[0]
    rec = recs[target_index]
    name = _short_model_name(rec.get("title"))
    price = _money_text(rec.get("current_price_cents"), rec.get("currency"))
    features = _item_features(rec)
    dominant = _dominant_dimension(persona)
    lowered = text.lower()
    attr = next(
        (label for label, keys in _ATTR_PATTERNS if any(key in lowered for key in keys)),
        None,
    )
    if attr:
        keys = dict(_ATTR_PATTERNS)[attr]
        matched = [feature for feature in features if any(key in feature.lower() for key in keys)]
        if matched:
            return "%s%s 的%s标签是「%s」，%s；更细的参数这次没返回，我不乱补。" % (
                opener,
                name,
                attr,
                "」「".join(matched),
                price,
            )
        return "%s这次返回的信息里没写 %s 的%s表现，只有%s这些标签，我不替它下结论；要是在意%s，我可以再帮你对比同价位另一款。" % (
            opener,
            name,
            attr,
            "、".join(features) if features else "基础商品信息",
            attr,
        )
    if "为什么" in text or "推荐" in text:
        return "%s我把它排第一，是按%s来选的：%s %s，核心优势是%s，适合%s。" % (
            opener,
            _DIMENSION_LABELS.get(dominant, "综合体验"),
            name,
            price,
            _advantage_text(rec, dominant),
            _audience_text(rec, dominant),
        )
    condition = str(rec.get("condition") or "").strip()
    condition_text = "，成色%s" % condition if condition else ""
    return "%s%s %s%s，标签是%s；按我的偏好它在几款里排第一，更细的参数这次没返回，我不乱补。你想比续航、拍照还是降噪，直接说就行。" % (
        opener,
        name,
        price,
        condition_text,
        "、".join(features) if features else "暂无",
    )


def _followup_answer(
    persona: Any, recs: List[Dict[str, Any]], message: str
) -> Optional[str]:
    text = str(message or "").strip()
    if not text or not recs or _NEW_REQUEST_RE.search(text):
        return None
    if _PRICE_DOWN_RE.search(text):
        return _price_down_answer(persona, recs)
    if _MORE_RE.search(text):
        return _more_answer(persona, recs)
    if _COMPARE_RE.search(text):
        return _compare_answer(persona, recs, text)
    if _ATTR_RE.search(text) or re.search(
        r"(怎么样|如何|值得|为什么|优点|缺点|适合|好不好|可以买吗|行不行)", text
    ):
        return _attribute_answer(persona, recs, text)
    return None


@dataclass
class Adjustment:
    budget_max_cents: Optional[int] = None
    budget_min_cents: Optional[int] = None
    budget_around_cents: Optional[int] = None
    features: List[str] = field(default_factory=list)
    exclude_terms: List[str] = field(default_factory=list)
    required_brand: Optional[str] = None
    category: Optional[str] = None
    reset: bool = False
    price_down: bool = False


_CATEGORY_TERMS = (
    ("手机", ("手机", "iphone", "redmi", "iqoo", "realme")),
    ("蓝牙耳机", ("蓝牙耳机", "耳机", "耳麦", "freebuds", "buds")),
    ("轻薄本", ("轻薄本", "笔记本", "电脑", "macbook", "thinkbook", "zenbook")),
    ("机械键盘", ("机械键盘", "键盘")),
    ("相机", ("相机", "微单", "单反")),
    ("平板", ("平板",)),
    ("扫地机器人", ("扫地机器人", "扫地机")),
    ("咖啡机", ("咖啡机",)),
)
_FEATURE_SYNONYMS = {
    "拍照": ("拍照", "影像", "相机", "镜头"),
    "续航": ("续航", "电池", "耐用"),
    "性能": ("性能", "处理器", "芯片", "流畅"),
    "降噪": ("降噪",),
    "轻薄": ("轻薄",),
    "便携": ("便携", "轻便", "轻一点", "轻点", "好带"),
    "静音": ("静音",),
    "办公": ("办公",),
    "游戏": ("游戏",),
    "通勤": ("通勤",),
    "旅行": ("旅行",),
    "追剧": ("追剧",),
    "学习": ("学习",),
    "佩戴": ("佩戴", "舒适"),
    "音质": ("音质", "音效"),
}
_BRAND_GROUPS = (
    ("苹果", ("苹果", "apple", "iphone")),
    ("华为", ("华为", "huawei")),
    ("小米", ("小米", "xiaomi")),
    ("红米", ("红米", "redmi")),
    ("iQOO", ("iqoo",)),
    ("realme", ("realme", "真我")),
    ("联想", ("联想", "thinkbook")),
    ("华硕", ("华硕", "zenbook")),
    ("荣耀", ("荣耀", "honor", "magicbook")),
    ("索尼", ("索尼", "sony")),
    ("漫步者", ("漫步者", "edifier", "neobuds")),
    ("佳能", ("佳能", "canon")),
    ("尼康", ("尼康", "nikon")),
    ("石头", ("石头",)),
    ("科沃斯", ("科沃斯",)),
    ("云鲸", ("云鲸",)),
    ("德龙", ("德龙",)),
    ("飞利浦", ("飞利浦", "philips")),
    ("柏翠", ("柏翠",)),
)
_SWITCH_CUE_RE = re.compile(
    r"(换成|改看|改买|换个品类|看看|想买|要买|买个|买台|买一部|换手机|换耳机)"
)
_PREF_CUE_RE = re.compile(
    r"(想要|我要|要个|更看重|看重|偏向|侧重|主要|希望|需要|优先|注重|在意|喜欢|好一点|好点|强一点|强点|好一些|强一些|带|要有)"
)
_QUESTION_RE = re.compile(r"(怎么样|如何|吗|呢|多少|什么|哪个好|值得|有没有|强不强|好不好|行不行|为什么)")


def _canonical_category(value: Optional[str]) -> Optional[str]:
    text = str(value or "").lower()
    if not text:
        return None
    for category, terms in _CATEGORY_TERMS:
        if any(term.lower() in text for term in terms):
            return category
    return None


def _brand_aliases(term: str) -> tuple:
    lowered = str(term or "").strip().lower()
    if not lowered:
        return ()
    for canonical, aliases in _BRAND_GROUPS:
        if lowered == canonical.lower() or any(
            lowered == alias.lower() or lowered in alias.lower() or alias.lower() in lowered
            for alias in aliases
        ):
            return aliases
    return (term,)


def _detect_brand(text: str) -> Optional[str]:
    lowered = str(text or "").lower()
    for canonical, aliases in _BRAND_GROUPS:
        if any(alias.lower() in lowered for alias in aliases):
            return canonical
    return None


def _extract_budget_max(text: str) -> Optional[int]:
    _, budget = extract_budget(text)
    if isinstance(budget, int):
        return budget
    match = re.search(
        r"(?:预算|降到|减到|控制在|不超过|最多|封顶|低于|少于)\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?",
        text,
        re.IGNORECASE,
    )
    if not match:
        match = re.search(
            r"[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?\s*(?:以内|以下|左右|封顶|之内|内)",
            text,
            re.IGNORECASE,
        )
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if unit in {"万", "w"}:
        value *= 10000
    elif unit in {"千", "k"}:
        value *= 1000
    return int(round(value * 100))


def _extract_budget_around(text: str) -> Optional[int]:
    match = re.search(
        r"(?:预算|价位|价格|大概)?\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?\s*(?:左右|上下|附近)",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if unit in {"万", "w"}:
        value *= 10000
    elif unit in {"千", "k"}:
        value *= 1000
    return int(round(value * 100))


def _extract_budget_min(text: str) -> Optional[int]:
    match = re.search(
        r"(?:预算|价位|价格|高于|大于|超过|至少)?\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?\s*(?:以上|起|往上)",
        text,
        re.IGNORECASE,
    )
    if not match:
        match = re.search(
            r"(?:高于|大于|超过|至少)\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?",
            text,
            re.IGNORECASE,
        )
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if unit in {"万", "w"}:
        value *= 10000
    elif unit in {"千", "k"}:
        value *= 1000
    return int(round(value * 100))


def _budget_allows(rec: Dict[str, Any], session: ConversationSession) -> bool:
    cents = rec.get("current_price_cents")
    if not isinstance(cents, int) or isinstance(cents, bool):
        return True
    if isinstance(session.budget_min_cents, int) and cents < session.budget_min_cents:
        return False
    if isinstance(session.budget_max_cents, int) and cents > session.budget_max_cents:
        return False
    return True


def _extract_adjust_features(text: str) -> List[str]:
    if _QUESTION_RE.search(text) and not _PREF_CUE_RE.search(text):
        return []
    lowered = str(text or "").lower()
    found: List[str] = []
    for feature, synonyms in _FEATURE_SYNONYMS.items():
        if any(synonym.lower() in lowered for synonym in synonyms):
            found.append(feature)
    return found


def _parse_adjustment(
    message: str,
    session: ConversationSession,
    state: PersonaState,
    recs: List[Dict[str, Any]],
) -> Optional[Adjustment]:
    """解析推荐后的多轮条件调整：预算、偏好、排除品牌、指定品牌、换品类。"""
    text = str(message or "").strip()
    if not text:
        return None
    adjustment = Adjustment()
    category = _canonical_category(text)
    current_category = _canonical_category(session.category) or _canonical_category(session.keyword)
    if category and (
        (current_category and category != current_category)
        or (current_category is None and _SWITCH_CUE_RE.search(text))
        or re.search(r"(换成|改看|改买|换个品类)", text)
    ):
        adjustment.category = category
        adjustment.reset = True
    around = _extract_budget_around(text)
    budget_min = None
    if around is not None:
        adjustment.budget_around_cents = around
        adjustment.budget_min_cents = int(round(around * 0.7))
        adjustment.budget_max_cents = int(round(around * 1.3))
    else:
        budget_min = _extract_budget_min(text)
        if budget_min is not None:
            adjustment.budget_min_cents = budget_min
        budget = _extract_budget_max(text)
        if budget_min is not None and not re.search(r"(以内|以下|封顶|左右|之内|内|到|至)", text):
            budget = None
        if budget is not None:
            adjustment.budget_max_cents = budget
    if adjustment.budget_max_cents is None and budget_min is None and _PRICE_DOWN_RE.search(text) and recs:
        top_cents = recs[0].get("current_price_cents")
        if isinstance(top_cents, int) and not isinstance(top_cents, bool) and top_cents > 0:
            target = int(top_cents * 0.9 // 10000) * 10000
            if target >= top_cents:
                target = max(100, top_cents - 100)
            adjustment.budget_max_cents = target
            adjustment.price_down = True
    brand = _detect_brand(text)
    if brand and not re.search(r"(不要|排除|不考虑|别要)", text) and re.search(
        r"(只看|只要|就要|要|想买|想要|买)", text
    ):
        adjustment.required_brand = brand
    for match in re.finditer(
        r"(?:不要|排除|不考虑|去掉|别要|除了)\s*([A-Za-z0-9\u4e00-\u9fa5]{1,10})",
        text,
    ):
        term = match.group(1).strip()
        for suffix in ("的", "了", "款", "品牌"):
            if term.endswith(suffix) and len(term) > len(suffix):
                term = term[: -len(suffix)]
        if not term or term in {"太贵", "贵", "便宜", "超预算", "预算", "钱", "太"}:
            continue
        if any(key in term for key in ("元", "块", "预算")):
            continue
        if any(
            term == feature or term in synonyms
            for feature, synonyms in _FEATURE_SYNONYMS.items()
        ):
            continue
        adjustment.exclude_terms.append(term)
    features = _extract_adjust_features(text)
    if features:
        adjustment.features = features
    if any(
        [
            adjustment.budget_max_cents is not None,
            adjustment.budget_min_cents is not None,
            adjustment.budget_around_cents is not None,
            adjustment.features,
            adjustment.exclude_terms,
            adjustment.required_brand,
            adjustment.category,
        ]
    ):
        return adjustment
    return None


def _rec_matches_terms(rec: Dict[str, Any], terms: tuple) -> bool:
    haystack = (
        "%s %s %s"
        % (rec.get("brand") or "", rec.get("title") or "", rec.get("shop_name") or "")
    ).lower()
    return any(str(term).lower() in haystack for term in terms if str(term).strip())


def _filter_adjusted_records(
    recs: List[Dict[str, Any]], state: PersonaState
) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for rec in recs:
        if state.required_brand and not _rec_matches_terms(
            rec, _brand_aliases(state.required_brand)
        ):
            continue
        if any(
            _rec_matches_terms(rec, _brand_aliases(term)) for term in state.excluded_terms
        ):
            continue
        result.append(rec)
    return result


def _rec_feature_text(rec: Dict[str, Any]) -> str:
    values = [str(value) for value in (rec.get("features") or []) if isinstance(value, str)]
    aspects = rec.get("aspects") if isinstance(rec.get("aspects"), dict) else {}
    values.extend(str(value) for value in aspects.values())
    return " ".join(values).lower()


def _boost_adjusted_records(
    recs: List[Dict[str, Any]], features: List[str]
) -> List[Dict[str, Any]]:
    if not features:
        return list(recs)

    def score(rec: Dict[str, Any]) -> int:
        text = _rec_feature_text(rec)
        return sum(1 for feature in features if feature.lower() in text)

    return sorted(recs, key=lambda rec: -score(rec))


def _adjustment_summary(
    adjustment: Adjustment, session: ConversationSession, state: PersonaState
) -> str:
    parts: List[str] = []
    if adjustment.category:
        parts.append("换成%s" % adjustment.category)
    if adjustment.budget_around_cents is not None:
        parts.append("预算%d元左右" % round(adjustment.budget_around_cents / 100))
    elif isinstance(session.budget_min_cents, int) and isinstance(session.budget_max_cents, int):
        parts.append(
            "预算%d-%d元"
            % (round(session.budget_min_cents / 100), round(session.budget_max_cents / 100))
        )
    elif isinstance(session.budget_min_cents, int):
        parts.append("预算%d元以上" % round(session.budget_min_cents / 100))
    elif adjustment.budget_max_cents is not None and isinstance(
        session.budget_max_cents, int
    ):
        parts.append("预算%d元以内" % round(session.budget_max_cents / 100))
    if state.adjust_features:
        parts.append("要%s" % "、".join(state.adjust_features))
    if state.required_brand:
        parts.append("只看%s" % state.required_brand)
    if state.excluded_terms:
        parts.append("不要%s" % "、".join(state.excluded_terms))
    return " + ".join(parts) if parts else "新条件"


class PersonaFlow:
    """对话层角色化编排器：包一层 ConversationManager，不改动其原有行为。"""

    def __init__(self, manager: ConversationManager, metrics: Any = None) -> None:
        self.manager = manager
        self.metrics = metrics
        self._states: Dict[str, PersonaState] = {}
        self._states_lock = threading.Lock()

    def _record(
        self,
        event_type: str,
        session_id: Optional[str] = None,
        persona_id: Optional[str] = None,
        **meta: Any,
    ) -> None:
        if self.metrics is None:
            return
        try:
            self.metrics.record(event_type, session_id, persona_id, meta or None)
        except Exception:  # noqa: BLE001 - 埋点失败不阻断对话
            return

    def rate_trust(self, session_id: str, score: float) -> None:
        """记录用户对本次角色推荐的主观信任评分（1-5）。"""
        self._record("persona_trust_rated", session_id, score=score)

    def __getattr__(self, name: str) -> Any:
        # 未覆盖的会话管理接口（session_summary / delete_session 等）透传给底层 manager
        return getattr(self.manager, name)

    def _state(self, session: ConversationSession) -> PersonaState:
        with self._states_lock:
            state = self._states.get(session.session_id)
            if state is None:
                state = self._state_from_session(session)
                self._states[session.session_id] = state
            return state

    def get_state(self, session_id: str) -> PersonaState:
        return self._state(self.manager.get_session(session_id))

    @staticmethod
    def _state_from_session(session: ConversationSession) -> PersonaState:
        raw = session.persona_profile if isinstance(session.persona_profile, dict) else {}
        profile = UserProfile(
            tendency=dict(raw.get("tendency") or {}),
            category=raw.get("category"),
            price_sensitivity=raw.get("price_sensitivity"),
            selected_persona_id=raw.get("selected_persona_id"),
            category_scores=dict(raw.get("category_scores") or {}),
        )
        return PersonaState(
            profile=profile,
            active_persona_id=session.active_persona_id,
            awaiting_selection=session.persona_awaiting_selection,
            awaiting_cold_start=session.persona_awaiting_cold_start,
            candidates=list(session.persona_candidates),
            pending_message=session.persona_pending_message,
            adjust_features=[
                str(item) for item in (raw.get("adjust_features") or []) if str(item).strip()
            ],
            excluded_terms=[
                str(item) for item in (raw.get("excluded_terms") or []) if str(item).strip()
            ],
            required_brand=raw.get("required_brand") or None,
        )

    def _persist(self, session: ConversationSession, state: PersonaState) -> None:
        """把角色状态写回会话并持久化（MySQL 会话仓库启用时随会话落库）。"""
        session.persona_profile = {
            "tendency": dict(state.profile.tendency),
            "category": state.profile.category,
            "price_sensitivity": state.profile.price_sensitivity,
            "selected_persona_id": state.profile.selected_persona_id,
            "category_scores": dict(state.profile.category_scores),
            "adjust_features": list(state.adjust_features),
            "excluded_terms": list(state.excluded_terms),
            "required_brand": state.required_brand,
        }
        session.active_persona_id = state.active_persona_id
        session.persona_candidates = list(state.candidates)
        session.persona_pending_message = state.pending_message
        session.persona_awaiting_selection = state.awaiting_selection
        session.persona_awaiting_cold_start = state.awaiting_cold_start
        self.manager._save_session(session)

    async def chat(
        self,
        message: str,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> ConversationResult:
        clean_message = sanitize_text(message).strip()
        if not clean_message:
            raise ValueError("message must not be empty")
        if len(clean_message) > 10000:
            raise ValueError("message must not exceed 10000 characters")
        if session_id is None:
            session = self.manager.create_session(user_id=user_id)
        else:
            session = self.manager.get_session(session_id, user_id=user_id)
        state = self._state(session)

        # 1. 冷启动兜底题回答
        if state.awaiting_cold_start:
            parsed = parse_tag_answers(clean_message)
            if parsed["tags"]:
                apply_tag_selection(state.profile, parsed["tags"])
            if parsed["price_sensitivity"]:
                state.profile.price_sensitivity = parsed["price_sensitivity"]
            original_need = state.pending_message
            budget_label = next(
                (label for label in _BUDGET_OPTION_LABELS if label in clean_message), None
            )
            if not parsed["tags"] and not parsed["price_sensitivity"]:
                apply_text(state.profile, clean_message)
            elif original_need:
                # 冷启动回答只补充偏好，不能覆盖用户最初的购物需求。
                supplement = clean_message
                if budget_label and _BUDGET_OPTION_HINTS.get(budget_label):
                    supplement = "%s，%s" % (clean_message, _BUDGET_OPTION_HINTS[budget_label])
                clean_message = "%s\n补充偏好：%s" % (original_need, supplement)
            state.awaiting_cold_start = False
            self._persist(session, state)

        # 2. 等待选角色
        if state.awaiting_selection and state.candidates:
            selected = parse_persona_selection(clean_message, state.candidates)
            if selected:
                previous = state.profile.selected_persona_id
                state.active_persona_id = selected
                state.awaiting_selection = False
                apply_events(state.profile, [{"type": "select_persona", "persona_id": selected}])
                self._record("persona_selected", session.session_id, selected)
                if previous == selected:
                    self._record("persona_reselected", session.session_id, selected)
                need = state.pending_message or clean_message
                state.pending_message = None
                self._persist(session, state)
                result = await self.manager.chat(
                    need,
                    session.session_id,
                    user_id=user_id,
                    persona=self._persona_payload(selected),
                )
                return self._apply_persona(result, state)
            # 没选到：把这条消息当作新需求/补充重新匹配
            apply_text(state.profile, clean_message)
            self._apply_budget(state.profile, clean_message)
            return self._present_personas(session, state, clean_message)

        # 3. 已有角色：先看是否要换角色，否则直接走底层对话再按角色重排
        if state.active_persona_id:
            switch_target = self._parse_switch_request(clean_message)
            if switch_target == "__present__":
                return self._present_personas(session, state, clean_message)
            if switch_target:
                state.active_persona_id = switch_target
                apply_events(
                    state.profile, [{"type": "select_persona", "persona_id": switch_target}]
                )
                self._record("persona_switched", session.session_id, switch_target)
                self._persist(session, state)
                need = session.turns[-1].user if session.turns else clean_message
                result = await self.manager.chat(
                    need,
                    session.session_id,
                    user_id=user_id,
                    persona=self._persona_payload(switch_target),
                )
                return self._apply_persona(result, state)
            recs = [
                rec
                for rec in (session.last_recommendations or [])
                if isinstance(rec, dict)
            ]
            adjustment = _parse_adjustment(clean_message, session, state, recs)
            if adjustment is not None:
                adjusted = await self._apply_adjustment(
                    session, state, clean_message, adjustment, user_id=user_id
                )
                if adjusted is not None:
                    return adjusted
            followup = await self._persona_followup(session, state, clean_message)
            if followup is not None:
                return followup
            apply_text(state.profile, clean_message)
            self._persist(session, state)
            result = await self.manager.chat(
                clean_message,
                session.session_id,
                user_id=user_id,
                persona=self._persona_payload(state.active_persona_id),
            )
            return self._apply_persona(result, state)

        # 4. 首次需求：构建画像 → 冷启动判断 / 推 Top 5
        apply_text(state.profile, clean_message)
        self._apply_budget(state.profile, clean_message)
        if needs_cold_start_questions(state.profile, clean_message):
            state.awaiting_cold_start = True
            state.pending_message = clean_message
            self._persist(session, state)
            return self._canned(
                session,
                clean_message,
                format_cold_start_questions(),
                "awaiting_persona_cold_start",
                quick_replies=cold_start_quick_replies(),
            )
        return self._present_personas(session, state, clean_message)

    @staticmethod
    def _parse_switch_request(message: str) -> Optional[str]:
        """已有角色时的换角请求：'换个博主' → '__present__'；直接点名角色 → persona_id。"""
        text = str(message or "").strip()
        if not text:
            return None
        for phrase in ("换个博主", "换博主", "换个角色", "换角色", "换个人", "换个主播"):
            if phrase in text:
                return "__present__"
        if len(text) <= 12:
            lowered = text.lower()
            for persona in list_personas():
                if persona.name in text or persona.persona_id in lowered:
                    return persona.persona_id
        return None

    async def _llm_persona_reply(
        self,
        persona: Any,
        recs: List[Dict[str, Any]],
        message: str,
        mode: str,
        summary: str = "",
        old_recs: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[str]:
        """调用对话模型，按角色人设 + 行为/语言/事实约束生成推荐或追问回复。"""
        agent = getattr(self.manager, "agent", None)
        provider = getattr(agent, "llm_provider", None) if agent is not None else None
        if provider is None or not recs:
            return None
        try:
            from ..llm.schemas import LLMMessage
        except Exception:  # noqa: BLE001
            return None
        weights = dict(getattr(persona, "weights", {}) or {})
        dominant = max(weights, key=lambda dim: float(weights.get(dim, 0.0))) if weights else ""
        rec_lines = []
        for index, rec in enumerate(recs[:3], 1):
            parts = [str(rec.get("title") or "").strip(), _price_text(rec)]
            condition = str(rec.get("condition") or "").strip()
            if condition:
                parts.append("成色%s" % condition)
            features = [str(f).strip() for f in (rec.get("features") or []) if str(f).strip()]
            if features:
                parts.append("标签：%s" % "、".join(features[:4]))
            rec_lines.append("%d. %s" % (index, " | ".join(parts)))
        system = "\n".join(
            [
                "你是 EviPick 的带货博主角色回复 Agent，当前角色「%s」。" % persona.name,
                "[Persona] 人设：%s；口头禅：%s（自然融入一次即可，不要硬塞）；说话风格：%s；偏好维度：%s。"
                % (
                    persona.tagline,
                    persona.catchphrase,
                    persona.voice,
                    _DIMENSION_OPENINGS.get(dominant, dominant),
                ),
                "[Behavior] 只根据下面给出的候选商品和用户消息回答，不改变候选集合、价格和事实。条件调整时先用一句自然的话回应用户的新条件，再按“主推 + 备选”介绍本轮候选（只有一款就直说这款符合条件）；普通追问时直接回答用户问题，不要机械重复三款；首次推荐时按“优先推荐 + 备选 + 价差 + 核心优势 + 适合人群”说清楚。",
                "[Language] 口语化、短句、像真人博主聊天；不要用“按你刚调的条件（…）重新筛了一遍”这种模板句；人民币价格写成“2899 元”；不要分点、不要标题、不要 Markdown；整体控制在 3-4 句内。",
                "[Constraint] 不得编造价格、参数、型号或卖点；提到的每个价格必须来自候选列表或两款价差；没有返回的信息就说这次没返回，不替它下结论；不要提 eBay 或知乎。",
            ]
        )
        lines = [
            "用户消息：%s" % message,
            "本轮类型：%s"
            % {"recommend": "首次/重新推荐", "adjustment": "条件调整", "followup": "继续追问"}.get(
                mode, mode
            ),
        ]
        if summary:
            lines.append("本轮条件：%s" % summary)
        if mode == "adjustment" and old_recs:
            lines.append("上一轮推荐：%s" % "、".join(str(r.get("title") or "") for r in old_recs[:3]))
        lines.append("当前候选（已按角色偏好排序，只能从这里选）：")
        lines.extend(rec_lines)
        if mode == "followup":
            lines.append("要求：直接回答用户这个问题；如问续航/拍照/降噪等具体参数，只能引用候选里的标签，没写就明说没返回。")
        elif mode == "adjustment":
            lines.append("要求：先自然回应用户调整后的条件，再介绍本轮候选；不要出现“重新筛了一遍”这种机械说法。")
        else:
            lines.append("要求：按主推、备选顺序介绍候选，说清价格、核心优势、适合人群，有价差可顺带说省多少。")
        try:
            response = await provider.complete(
                [LLMMessage("system", system), LLMMessage("user", "\n".join(lines))],
                max_tokens=420,
                temperature=0.6,
            )
        except Exception:  # noqa: BLE001 - 模型失败时回退模板
            return None
        text = str(getattr(response, "text", "") or "").strip()
        if not text or len(text) > 520 or re.search(r"ebay|知乎", text, re.IGNORECASE):
            return None
        allowed = set()
        for rec in list(recs) + list(old_recs or []):
            cents = rec.get("current_price_cents")
            if isinstance(cents, int) and not isinstance(cents, bool):
                allowed.add(round(cents / 100.0, 2))
        for i in range(len(recs)):
            for j in range(i + 1, len(recs)):
                a = recs[i].get("current_price_cents")
                b = recs[j].get("current_price_cents")
                if isinstance(a, int) and isinstance(b, int):
                    allowed.add(round(abs(a - b) / 100.0, 2))
        for number in re.findall(r"\d+(?:\.\d+)?", "%s %s" % (message, summary)):
            allowed.add(round(float(number), 2))
        for match in re.finditer(r"(\d+(?:\.\d+)?)\s*元", text):
            if round(float(match.group(1)), 2) not in allowed:
                return None
        return text

    async def _apply_adjustment(
        self,
        session: ConversationSession,
        state: PersonaState,
        message: str,
        adjustment: Adjustment,
        user_id: Optional[str] = None,
    ) -> Optional[ConversationResult]:
        """按多轮调整后的条件重新搜索、过滤/加权候选，并沿用当前角色口吻回答。"""
        if not state.active_persona_id:
            return None
        try:
            persona = get_persona(state.active_persona_id)
        except KeyError:
            return None
        old_recs = [
            rec for rec in (session.last_recommendations or []) if isinstance(rec, dict)
        ]
        if adjustment.reset:
            state.adjust_features = []
            state.excluded_terms = []
            state.required_brand = None
            session.budget_min_cents = None
            session.budget_max_cents = None
            session.features = []
            session.category = None
            session.keyword = None
            session.search_query = None
            session.last_recommendations = []
        if adjustment.budget_max_cents is not None:
            session.budget_max_cents = adjustment.budget_max_cents
            if adjustment.budget_min_cents is None:
                session.budget_min_cents = None
        if adjustment.budget_min_cents is not None:
            session.budget_min_cents = adjustment.budget_min_cents
            if adjustment.budget_max_cents is None:
                session.budget_max_cents = None
        for feature in adjustment.features:
            if feature not in state.adjust_features:
                state.adjust_features.append(feature)
        if adjustment.required_brand:
            state.required_brand = adjustment.required_brand
            state.excluded_terms = [
                term
                for term in state.excluded_terms
                if not _rec_matches_terms(
                    {"brand": state.required_brand, "title": state.required_brand},
                    _brand_aliases(term),
                )
            ]
        for term in adjustment.exclude_terms:
            if term not in state.excluded_terms:
                state.excluded_terms.append(term)
            if state.required_brand and _rec_matches_terms(
                {"brand": state.required_brand, "title": state.required_brand},
                _brand_aliases(term),
            ):
                state.required_brand = None
        base = (
            adjustment.category
            or _canonical_category(session.category)
            or _canonical_category(session.keyword)
            or session.category
            or session.keyword
        )
        if not base:
            return None
        parts = [str(base)]
        if state.required_brand:
            parts.append(state.required_brand)
        if state.adjust_features:
            parts.append(" ".join(state.adjust_features))
        if adjustment.budget_around_cents is not None:
            parts.append("预算%d元左右" % round(adjustment.budget_around_cents / 100))
        elif isinstance(session.budget_max_cents, int) and session.budget_max_cents > 0:
            parts.append("预算%d元以内" % round(session.budget_max_cents / 100))
        query = "，".join(parts)
        self._persist(session, state)
        result = await self.manager.chat(
            query,
            session.session_id,
            user_id=user_id,
            persona=self._persona_payload(state.active_persona_id),
        )
        result = self._apply_persona(result, state)
        recs = [
            rec
            for rec in (result.response.trace.get("recommendations") or [])
            if isinstance(rec, dict)
        ]
        recs = [rec for rec in recs if _budget_allows(rec, session)]
        filtered = _filter_adjusted_records(recs, state)
        boosted = _boost_adjusted_records(filtered, state.adjust_features)
        summary = _adjustment_summary(adjustment, session, state)
        opener = _FOLLOWUP_OPENERS.get(persona.persona_id, "")
        if not boosted:
            session.last_recommendations = old_recs
            if adjustment.price_down and old_recs:
                answer = _price_down_answer(persona, old_recs)
            elif old_recs:
                answer = (
                    "%s按你刚调的条件（%s）没筛到合适的，前面那几款先留着参考；"
                    "可以把预算或条件放宽一点再试。" % (opener, summary)
                )
            else:
                answer = "%s按你刚调的条件（%s）没筛到合适的，可以把预算或条件放宽一点再试。" % (
                    opener,
                    summary,
                )
            result.response.answer = answer
            result.response.trace["recommendations"] = []
            result.response.trace["workflow_stage"] = "persona_adjusted_no_match"
            if session.turns:
                session.turns[-1].assistant = answer
            self.manager._save_session(session)
            self._record(
                "persona_adjustment_no_match", session.session_id, persona.persona_id
            )
            return result
        for index, rec in enumerate(boosted, 1):
            rec["rank"] = index
        result.response.trace["recommendations"] = boosted
        session.last_recommendations = boosted
        if adjustment.features or adjustment.reset:
            session.features = list(state.adjust_features)
        llm_answer = await self._llm_persona_reply(
            persona,
            boosted,
            message,
            mode="adjustment",
            summary=summary,
            old_recs=old_recs,
        )
        answer = llm_answer or (
            "按你刚调的条件（%s）重新筛了一遍。%s"
            % (summary, _natural_persona_answer(persona, boosted))
        )
        result.response.answer = answer
        result.response.trace["workflow_stage"] = "persona_adjusted"
        if session.turns:
            session.turns[-1].assistant = answer
        self._persist(session, state)
        self.manager._save_session(session)
        self._record(
            "persona_adjustment_completed", session.session_id, persona.persona_id
        )
        return result

    async def _persona_followup(
        self,
        session: ConversationSession,
        state: PersonaState,
        message: str,
    ) -> Optional[ConversationResult]:
        """已有推荐后的继续追问：优先走对话模型按角色与规则回答，模型不可用时回退规则。"""
        recs = [
            rec for rec in (session.last_recommendations or []) if isinstance(rec, dict)
        ]
        if not recs or not state.active_persona_id:
            return None
        try:
            persona = get_persona(state.active_persona_id)
        except KeyError:
            return None
        fallback = _followup_answer(persona, recs, message)
        llm_answer = None
        if fallback or (_QUESTION_RE.search(message) and len(message) <= 40):
            llm_answer = await self._llm_persona_reply(
                persona, recs, message, mode="followup"
            )
        answer = llm_answer or fallback
        if not answer:
            return None
        result = self._canned(session, message, answer, "persona_followup")
        result.response.trace["persona"] = {
            "persona_id": persona.persona_id,
            "name": persona.name,
            "tagline": persona.tagline,
            "catchphrase": persona.catchphrase,
            "voice": persona.voice,
        }
        self._record("persona_followup_completed", session.session_id, persona.persona_id)
        return result

    @staticmethod
    def _apply_budget(profile: UserProfile, message: str) -> None:
        _, budget_max = extract_budget(message)
        if budget_max is not None:
            profile.price_sensitivity = infer_price_sensitivity(
                budget_max, profile.category
            )

    def _present_personas(
        self, session: ConversationSession, state: PersonaState, message: str
    ) -> ConversationResult:
        matches = match_personas(state.profile, top_n=5)
        state.candidates = matches
        state.awaiting_selection = True
        state.pending_message = message
        self._persist(session, state)
        self._record("persona_cards_shown", session.session_id, count=len(matches))
        return self._canned(
            session,
            message,
            format_persona_cards(matches),
            "awaiting_persona_selection",
            quick_replies=persona_selection_quick_replies(matches),
        )

    @staticmethod
    def _persona_payload(persona_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not persona_id:
            return None
        try:
            persona = get_persona(persona_id)
        except KeyError:
            return None
        return {
            "persona_id": persona.persona_id,
            "name": persona.name,
            "tagline": persona.tagline,
            "catchphrase": persona.catchphrase,
            "voice": persona.voice,
            "weights": dict(persona.weights),
        }

    def _apply_persona(
        self, result: ConversationResult, state: PersonaState
    ) -> ConversationResult:
        response = result.response
        persona_id = state.active_persona_id
        if not persona_id:
            return result
        try:
            persona = get_persona(persona_id)
        except KeyError:
            return result
        recs = response.trace.get("recommendations") if isinstance(response.trace, dict) else None
        persona_trace = dict(response.trace.get("persona") or {})
        persona_trace.update({
            "persona_id": persona.persona_id,
            "name": persona.name,
            "tagline": persona.tagline,
            "catchphrase": persona.catchphrase,
            "voice": persona.voice,
        })
        response.trace["persona"] = persona_trace
        if not isinstance(recs, list) or not recs:
            return result
        llm_trace = response.trace.get("llm") if isinstance(response.trace.get("llm"), dict) else {}
        if llm_trace.get("answer_source") in {"llm", "llm_verifier_rewrite"}:
            # LLM 已按角色口吻与 persona.ranked 顺序生成回答，保留其文本与推荐顺序
            self._record("persona_recommendation_completed", result.session_id, persona_id)
            return result
        details = {}
        items = []
        for rec in recs:
            if not isinstance(rec, dict) or not rec.get("sku_id"):
                continue
            sku = str(rec["sku_id"])
            items.append(rec)
            details[sku] = {
                "brand": rec.get("brand"),
                "color": rec.get("color"),
                "condition": rec.get("condition"),
                "aspects": rec.get("aspects") or {},
            }
        if not items:
            return result
        session = self.manager.get_session(result.session_id)
        ranked_recs: List[Dict[str, Any]] = []
        by_sku = {str(rec["sku_id"]): rec for rec in items}
        ranked_order = persona_trace.get("ranked")
        if isinstance(ranked_order, list) and ranked_order:
            # 复用 Agent 阶段（含 LLM 三维打分）已算好的角色排序，避免二次排序不一致
            for entry in ranked_order:
                if not isinstance(entry, dict):
                    continue
                original = by_sku.get(str(entry.get("sku_id")))
                if original is None:
                    continue
                merged = dict(original)
                merged["rank"] = len(ranked_recs) + 1
                ranked_recs.append(merged)
        if not ranked_recs:
            try:
                ranking = recommend_for_persona(
                    persona,
                    items,
                    details=details,
                    budget_max_cents=session.budget_max_cents,
                    top_n=3,
                )
            except Exception:  # noqa: BLE001 - 角色重排失败时保留原推荐，不阻断对话
                return result
            ranked_entries = ranking.get("recommendations") or []
            for entry in ranked_entries:
                original = by_sku.get(str(entry.get("sku_id")))
                if original is None:
                    continue
                merged = dict(original)
                merged["rank"] = len(ranked_recs) + 1
                merged["persona_score"] = entry.get("score")
                merged["dimension_scores"] = entry.get("dimension_scores")
                ranked_recs.append(merged)
            if ranked_recs:
                response.trace["persona"]["ranking"] = {
                    "pool_count": ranking["pool"]["count"],
                    "persona_scores": ranking.get("scores"),
                }
        if not ranked_recs:
            return result
        response.trace["recommendations"] = ranked_recs
        session.last_recommendations = ranked_recs
        self.manager._save_session(session)
        self._record("persona_recommendation_completed", result.session_id, persona_id)

        response.answer = _natural_persona_answer(persona, ranked_recs)
        return result

    def _canned(
        self,
        session: ConversationSession,
        user_message: str,
        answer: str,
        stage: str,
        quick_replies: Optional[Dict[str, Any]] = None,
    ) -> ConversationResult:
        trace: Dict[str, Any] = {
            "route": "persona",
            "workflow_stage": stage,
            "tools": [],
            "plan": [],
            "evidence": EvidenceStore().summary(),
            "llm": {},
            "recommendations": [],
        }
        if quick_replies:
            trace["quick_replies"] = quick_replies
        response = AgentResponse(
            run_id=uuid.uuid4().hex,
            intent=Intent.OPEN_ENDED,
            answer=answer,
            verified=True,
            issues=[],
            trace=trace,
        )
        turn_id = session.turns[-1].turn_id + 1 if session.turns else 1
        now = datetime.now().isoformat(timespec="seconds")
        session.turns.append(
            ConversationTurn(
                turn_id=turn_id,
                user=user_message,
                assistant=answer,
                intent=response.intent.value,
                created_at=now,
            )
        )
        if len(session.turns) > self.manager.max_turns:
            session.turns = session.turns[-self.manager.max_turns :]
        session.updated_at = now
        self.manager._save_session(session)
        return ConversationResult(session.session_id, turn_id, response)
