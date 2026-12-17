from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .commerce import (
    COMMERCE_OFFER_DETAILS,
    COMMERCE_PRICE_HISTORY,
    COMMERCE_SEARCH,
    COMMERCE_SEARCH_MODELS,
)
from .models import Goal, Intent, Route


ROUTES = {
    Intent.PRODUCT_RECOMMEND: Route(
        Intent.PRODUCT_RECOMMEND,
        "agent_loop",
        [
            COMMERCE_SEARCH,
            COMMERCE_OFFER_DETAILS,
            "xhs_search_feeds",
            "xhs_model_extract",
            "xhs_product_review",
            COMMERCE_SEARCH_MODELS,
        ],
        8,
    ),
    Intent.PRICE_COMPARE: Route(
        Intent.PRICE_COMPARE,
        "workflow",
        [COMMERCE_SEARCH, COMMERCE_OFFER_DETAILS],
        4,
        "tpl_price_compare",
    ),
    Intent.TIMING_ADVICE: Route(
        Intent.TIMING_ADVICE,
        "workflow",
        [COMMERCE_SEARCH, COMMERCE_OFFER_DETAILS, COMMERCE_PRICE_HISTORY],
        5,
        "tpl_timing",
    ),
    Intent.PRICE_MONITOR_SET: Route(
        Intent.PRICE_MONITOR_SET,
        "workflow",
        [COMMERCE_SEARCH, COMMERCE_OFFER_DETAILS, "price_monitor_create"],
        5,
        "tpl_monitor_set",
    ),
    Intent.BUDGET_ALLOCATE: Route(
        Intent.BUDGET_ALLOCATE,
        "workflow",
        [],
        0,
        "unsupported_budget_allocate",
    ),
    Intent.OPEN_ENDED: Route(Intent.OPEN_ENDED, "autonomous", [], 20, confidence=0.4),
}

FEATURE_ALIASES = {
    "游戏": ["游戏", "打游戏", "电竞"],
    "静音": ["静音", "安静", "声音小", "睡眠浅"],
    "无线": ["无线", "蓝牙", "不插线"],
    "浅色": ["浅色", "白色", "颜值", "好看"],
    "办公": ["办公", "在家工作", "在家办公"],
    "降噪": ["降噪", "通勤", "地铁"],
    "送礼": ["送人", "送礼", "礼物"],
}


class FallbackIntentRouter:
    """语义 LLM 路由不可用时使用的保守降级分类器。

    启用 LLM 的正常流程可以替换此初始意图。该分类器只识别明确的高信号表达，
    不应扩张成第二套自然语言理解系统。
    """

    def route(self, text: str) -> Route:
        normalized = text.lower().strip()
        # 写入意图必须同时包含明确的监控动作和目标价格；“不要提醒我”等表达
        # 必须保持只读。
        monitor_negated = bool(re.search(r"(?:不要|不用|无需|别)\s*(?:再)?(?:提醒|监控|盯)", normalized))
        if not monitor_negated and re.search(
            r"(?:提醒我|通知我|帮我盯|降价提醒|价格监控)", normalized
        ):
            return ROUTES[Intent.PRICE_MONITOR_SET]
        timing_negated = bool(re.search(r"(?:不是|不想|不要)\s*(?:问|看|考虑)?\s*(?:现在买|什么时候买|购买时机)", normalized))
        timing_signal = bool(
            re.search(r"(?:现在|目前).{0,6}(?:买|入手|能买|可以买)", normalized)
            or re.search(r"(?:什么时候|何时).{0,4}(?:买|入手)", normalized)
            or re.search(r"(?:该不该|要不要).{0,4}(?:买|等)", normalized)
            or re.search(r"(?:等|等到|赶|赶在).{0,6}(?:双十一|618|双十二)", normalized)
            or re.search(r"(?:双十一|618|双十二).{0,6}(?:买|入手|促销)", normalized)
        )
        if timing_signal and not timing_negated:
            return ROUTES[Intent.TIMING_ADVICE]
        if self._contains(normalized, ["怎么分配", "预算分配", "购物计划"]) or self._looks_multi_category(normalized):
            return ROUTES[Intent.BUDGET_ALLOCATE]
        if re.search(r"(?:历史最低|什么价|多少钱|价格多少|查价|贵不贵|比价|历史价格|(?:查|看|问|想知道).{0,4}价格)", normalized):
            return ROUTES[Intent.PRICE_COMPARE]
        if extract_jd_sku(normalized, require_url=True):
            return ROUTES[Intent.PRICE_COMPARE]
        if ("小红书" in normalized or "红薯" in normalized) and self._contains(
            normalized, ["搜", "查", "看", "口碑", "评价", "体验", "用着", "怎么样"]
        ):
            return ROUTES[Intent.PRODUCT_RECOMMEND]
        category = extract_category(normalized)
        # 当智能体询问用户想买什么时，只回复品类是一种常见的补充回答。
        # 更明确的时机或价格意图已在上方处理。
        if category:
            return ROUTES[Intent.PRODUCT_RECOMMEND]
        if _looks_like_purchase_request(normalized):
            return ROUTES[Intent.PRODUCT_RECOMMEND]
        return ROUTES[Intent.OPEN_ENDED]

    @staticmethod
    def _contains(text: str, phrases: List[str]) -> bool:
        return any(phrase in text for phrase in phrases)

    @staticmethod
    def _looks_multi_category(text: str) -> bool:
        return len(extract_categories(text)) >= 2 and bool(re.search(r"预算|\d+\s*元", text))


# 为现有调用方保留的向后兼容公开名称。新代码应明确表达降级职责，
# 并对结构化目标使用 PolicyRouter。
IntentRouter = FallbackIntentRouter


class PolicyRouter:
    """将结构化目标映射到工作流，并校验平台可用性。"""

    def route(self, goal: Goal) -> Route:
        return ROUTES[goal.intent]

    def platform_issue(self, goal: Goal, data_source: str) -> Optional[str]:
        requested = (goal.platform or "").lower()
        if not requested:
            return None
        if requested == "xhs":
            # 小红书是独立注册的辅助证据工具，不依赖当前配置的商品价格源。
            return None
        available = self.source_platform(data_source)
        if requested == "all":
            return "cross_platform_search_unavailable"
        if available and requested != available:
            return "requested_platform_unavailable"
        return None

    @staticmethod
    def source_platform(data_source: str) -> Optional[str]:
        if data_source == "ebay_browse_api":
            return "ebay"
        if data_source == "mock_jd" or "jd" in data_source or "ant_planet" in data_source:
            return "jd"
        return None


def extract_category(text: str) -> Optional[str]:
    context = re.search(r"之前讨论的(?:商品|品类)是([^。\n]+)", text)
    if context:
        return context.group(1).strip()
    if is_budget_only(text):
        return None
    keyword = extract_search_keyword(text)
    if not keyword:
        return None
    if _is_action_only_keyword(keyword):
        return None
    if keyword.lower() in {
        "这",
        "那",
        "它",
        "这个",
        "那个",
        "这款",
        "那款",
        "第一个",
        "第二个",
        "第三个",
    }:
        return None
    if _looks_like_purchase_request(text.lower()) or re.search(
        r"什么价|贵不贵|比价|历史价格|现在买|什么时候买|提醒我|降到", text
    ):
        return _first_product_phrase(keyword)
    return _first_product_phrase(keyword) if _looks_like_standalone_product(text) else None


def extract_categories(text: str) -> List[str]:
    keyword = extract_search_keyword(text)
    if not keyword:
        return []
    parts = [
        _first_product_phrase(value)
        for value in re.split(r"、|以及|和|跟|与", keyword)
    ]
    return list(dict.fromkeys(value for value in parts if value))


def _normalize_money_text(text: str) -> str:
    aliases = r"(?:HK\$|US\$|A\$|C\$|S\$|\$|€|£|USD|HKD|AUD|CAD|SGD|EUR|GBP|CNY|人民币|美元|美金|港币|港元|澳元|加元|欧元|英镑)"
    text = re.sub(aliases + r"\s*(?=\d)", "¥", text, flags=re.I)
    return re.sub(r"(?<=\d)\s*" + aliases + r"(?=\s|以内|以下|左右|[,，。]|$)", "元", text, flags=re.I)


BUDGET_MODIFIER = r"(?:是|约|大概|有|改为|改成|调到|调整为|提高到|降低到|降到|增加到|只有|最多|上限(?:为|是)?)?"


def is_budget_only(text: str) -> bool:
    first = _normalize_money_text(text.split("\n",1)[0]).strip(" ，。！？!?;")
    return bool(re.fullmatch(r"(?:那|我的|把)?预算\s*" + BUDGET_MODIFIER +
                            r"\s*(?:[¥￥$]|USD\s*|HKD\s*)?\s*\d+(?:\.\d+)?\s*(?:万|千|[wWkK])?\s*(?:元|块钱|块|美元|USD|HKD)?\s*(?:以内|以下|左右|吧|就行)?", first,re.I))


def extract_budget(text: str) -> Tuple[Optional[int], Optional[int]]:
    # Keep the numeric constraint in minor units; extract_currency preserves its
    # denomination separately. Currency conversion is never implied here.
    text = _normalize_money_text(text)
    unit_pattern = r"(?:万|千|[wWkK])?"
    patterns = [
        r"预算\s*" + BUDGET_MODIFIER + r"\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(%s)" % unit_pattern,
        r"[¥￥]?\s*(\d+(?:\.\d+)?)\s*(%s)\s*元?\s*(?:以内|以下|左右)" % unit_pattern,
        r"^\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(%s)\s*(?:元|块)?\s*(?:左右|上下)?(?:\s*[,，].*)?$" % unit_pattern,
        r"(?:我有|有)?\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(%s)\s*(?:元|块钱|块)?\s*预算" % unit_pattern,
        r"(?:^|[,，、;；]\s*)[¥￥]?\s*(\d+(?:\.\d+)?)\s*(%s)\s*(?:元|块)?\s*(?:左右|上下)?\s*(?:$|\n)" % unit_pattern,
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            value = float(match.group(1))
            unit = match.group(2)
            normalized_unit = (unit or "").lower()
            if normalized_unit in {"万", "w"}:
                value *= 10000
            elif normalized_unit in {"千", "k"}:
                value *= 1000
            return None, int(round(value * 100))
    return None, None


def extract_target_price(text: str) -> Optional[int]:
    text = _normalize_money_text(text)
    match = re.search(
        r"(?:降到|跌到|低于|不高于|目标价(?:是|为)?)\s*[¥￥]?\s*(\d+(?:\.\d+)?)",
        text,
    )
    return int(round(float(match.group(1)) * 100)) if match else None


def extract_platform(text: str) -> Optional[str]:
    normalized = text.lower()
    found = []
    ebay_negated = bool(re.search(r"(?:不用|不要|别|不在).{0,6}(?:ebay|易贝)", normalized))
    jd_negated = bool(re.search(r"(?:不用|不要|别|不在).{0,6}京东", normalized))
    xhs_negated = bool(re.search(r"(?:不用|不要|别|不看).{0,6}(?:小红书|红薯)", normalized))
    if not ebay_negated and re.search(
        r"(?:https?://[^\s]*ebay\.|(?<![a-z0-9])ebay(?![a-z0-9])|易贝)",
        normalized,
    ):
        found.append("ebay")
    if not jd_negated and re.search(r"(?:https?://[^\s]*jd\.com|京东)", normalized):
        found.append("jd")
    if not xhs_negated and re.search(r"(?:xiaohongshu\.com|小红书|红薯)", normalized):
        found.append("xhs")
    unique = list(dict.fromkeys(found))
    return unique[0] if len(unique) == 1 else ("all" if len(unique) > 1 else None)


def extract_currency(text: str) -> Optional[str]:
    for currency, pattern in (
        ("HKD", r"HK\$|港币|港元|(?<![A-Za-z])HKD(?![A-Za-z])"),
        ("AUD", r"A\$|澳元|(?<![A-Za-z])AUD(?![A-Za-z])"),
        ("CAD", r"C\$|加元|(?<![A-Za-z])CAD(?![A-Za-z])"),
        ("SGD", r"S\$|新加坡元|(?<![A-Za-z])SGD(?![A-Za-z])"),
        ("USD", r"US\$|\$|美元|美金|(?<![A-Za-z])USD(?![A-Za-z])"),
        ("EUR", r"€|欧元|(?<![A-Za-z])EUR(?![A-Za-z])"),
        ("GBP", r"£|英镑|(?<![A-Za-z])GBP(?![A-Za-z])"),
        ("CNY", r"¥|￥|人民币|(?<![A-Za-z])CNY(?![A-Za-z])|\d\s*元"),
    ):
        if re.search(pattern,text,re.I):
            return currency
    return None


def extract_jd_sku(text: str, require_url: bool = False) -> Optional[str]:
    """从桌面端或移动端商品 URL，或显式 SKU 标记中提取京东 SKU。"""
    url_match = re.search(
        r"(?:item\.jd\.com/(?:product/)?|item\.m\.jd\.com/product/)(\d{5,20})(?:\.html)?",
        text,
        re.IGNORECASE,
    )
    if url_match:
        return url_match.group(1)
    if require_url:
        return None
    label_match = re.search(r"\b(?:sku|商品编号|商品号)\s*[:：#]?\s*(\d{5,20})\b", text, re.IGNORECASE)
    return label_match.group(1) if label_match else None


def extract_search_keyword(text: str) -> Optional[str]:
    """移除对话式购物措辞，同时保留商品短语。"""
    clean = text.split("\n", 1)[0].strip()
    # A leading usage scenario is not the product: "我在家办公，推荐轻薄本".
    for clause in reversed(re.split(r"[,，。；;]", clean)):
        request = re.match(
            r"\s*(?:(?:请|麻烦)\s*)?(?:(?:帮我|给我)\s*)?"
            r"(?:推荐|选|挑|(?:我\s*)?(?:想要|想|准备|打算|要)?\s*(?:买|入手))"
            r"\s*(?:一下|下|一款|一个|一台|台|一瓶|一些)?\s*(.+)",
            clause,
        )
        if request and request.group(1).strip() not in {"吧", "一下", "下"}:
            clean = clause.strip()
            break
    clean = _normalize_money_text(clean)
    clean = re.sub(
        r"预算\s*" + BUDGET_MODIFIER + r"\s*[¥￥]?\s*\d+(?:\.\d+)?\s*(?:万|千|[wWkK])?\s*元?\s*(?:以内|以下|左右|上下)?\s*[,，、;；]?",
        " ",
        clean,
        flags=re.IGNORECASE,
    )
    clean = re.sub(
        r"(?:我有|有)?\s*[¥￥]?\s*\d+(?:\.\d+)?\s*(?:万|千|[wWkK])?\s*(?:元|块钱|块)?\s*预算\s*[,，、;；]?",
        " ",
        clean,
        flags=re.IGNORECASE,
    )
    clean = re.sub(
        r"[¥￥]?\s*\d+(?:\.\d+)?\s*(?:万|千|[wWkK])?\s*元?\s*(?:以内|以下|左右)\s*(?:的)?\s*[,，、;；]?",
        " ",
        clean,
        flags=re.IGNORECASE,
    )
    clean = clean.strip(" ,，。；;！!？?")
    clean = re.sub(r"^(?:你好|您好|哈喽)\s*[,，!！]?\s*", "", clean)
    clean = re.sub(r"^(?:请|麻烦|可以|能不能)?\s*(?:帮我|给我)\s*", "", clean)
    clean = re.sub(
        r"^(?:我\s*)?(?:(?:想|想要|准备|打算|要)\s*)?"
        r"(?:买|入手|选|挑|推荐|查一下|查询|搜索|查)\s*(?:一下|下|一款|一个|一台|台|一瓶|一些)?\s*",
        "",
        clean,
    )
    clean = re.sub(r"^(?:盯着|关注)\s*(?:一下)?\s*(?:这个|这款)?\s*", "", clean)
    clean = re.sub(
        r"[,，。；;！!？?\s]*(?:"
        r"降到|跌到|低于|不高于|目标价(?:是|为)?"
        r")\s*[¥￥]?\s*\d+(?:\.\d+)?\s*元?.*$",
        "",
        clean,
    )
    clean = re.sub(
        r"[,，。；;！!？?\s]*(?:"
        r"现在买还是.*|现在能买(?:吗)?|现在可以买(?:吗)?|该不该买|"
        r"什么时候买|历史最低(?:是多少)?|什么价|多少钱(?:在\s*(?:ebay|易贝)\s*上)?|"
        r"价格多少|查价|贵不贵|比价|历史价格|在\s*(?:ebay|易贝)\s*上|"
        r"有(?:什么|哪些)推荐|推荐一下|哪个好|怎么样|值不值得买"
        r")[？?。！!]*$",
        "",
        clean,
    )
    clean = re.sub(r"[,，。；;！!？?\s]*(?:提醒我|通知我)$", "", clean)
    clean = re.sub(r"(?:就行|就可以|都可以|即可)$", "", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" ,，。；;！!？?")
    return clean or None


def _looks_like_purchase_request(text: str) -> bool:
    return bool(
        re.search(
            r"(?:我\s*)?(?:想|想要|准备|打算|要)\s*(?:买|入手)"
            r"|(?:帮我|给我|请)\s*(?:推荐|选|挑)"
            r"|^\s*推荐\s*",
            text,
        )
    )


def _first_product_phrase(value: str) -> Optional[str]:
    first = re.split(r"[,，。；;！!？?]", value, maxsplit=1)[0].strip()
    return first or None


def _is_action_only_keyword(value: str) -> bool:
    """拒绝不包含商品名称的对话式工作流指令。"""
    normalized = re.sub(r"\s+", "", value.lower()).strip("，。！？!?~～")
    return bool(
        re.fullmatch(
            r"(?:那|那就|就)?(?:直接)?(?:请)?(?:帮我|给我)?"
            r"(?:推荐|查询|搜索|查|看看|看|继续推荐|继续查询)"
            r"(?:一下|下)?(?:京东)?(?:吧|呢|即可|就行)?",
            normalized,
        )
    )


def _looks_like_standalone_product(text: str) -> bool:
    first = text.split("\n", 1)[0].strip()
    if not first or len(first) > 50 or re.match(r"^[\d¥￥]", first):
        return False
    if any(
        phrase in first.lower()
        for phrase in (
            "你好",
            "您好",
            "谢谢",
            "继续",
            "随便看看",
            "帮助",
            "为什么",
            "怎么",
            "天气",
        )
    ):
        return False
    return bool(re.search(r"[\u4e00-\u9fffA-Za-z]", first))


def parse_goal(text: str, route: Route) -> Goal:
    budget_min, budget_max = extract_budget(text)
    features = [
        canonical
        for canonical, aliases in FEATURE_ALIASES.items()
        if any(alias.lower() in text.lower() for alias in aliases)
    ]
    category = extract_category(text)
    sku_id = extract_jd_sku(text)
    extracted_keyword = extract_search_keyword(text)
    return Goal(
        raw_text=text,
        intent=route.intent,
        category=category,
        keyword=sku_id or category or extracted_keyword or text.strip(),
        budget_min_cents=budget_min,
        budget_max_cents=budget_max,
        features=features,
        target_price_cents=extract_target_price(text),
        max_steps=route.max_steps,
        platform=extract_platform(text),
        search_query=sku_id or category or extracted_keyword or text.strip(),
        currency=extract_currency(text),
        action_type="write" if route.intent == Intent.PRICE_MONITOR_SET else "read",
    )
