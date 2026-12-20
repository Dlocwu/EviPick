from __future__ import annotations

import re
from typing import (
    Any,
    Dict,
    Optional,
)

from .models import Goal


# A conservative guard for computer searches. Unknown product families continue
# through the normal reviewer; this is not a whitelist of supported products.
LAPTOP = re.compile(
    r"笔记本|轻薄本|游戏本|商务本|超极本|\b(?:laptops?|notebooks?|ultrabooks?|"
    r"macbooks?|thinkpads?|matebooks?|zenbooks?)\b|surface\s+laptop",
    re.IGNORECASE,
)
COMPUTER = re.compile(r"电脑|计算机|台式|一体机|\b(?:computers?|desktops?|pcs?)\b", re.IGNORECASE)
OTHER_PRODUCT = re.compile(
    r"耳机|手机|键盘|鼠标|扫地|咖啡机|\b(?:headphones?|earbuds?|iphones?\w*|"
    r"smartphones?|keyboards?|mice|mouse)\b", re.IGNORECASE,
)
ACCESSORY = re.compile(
    r"配件|保护套|保护壳|电脑包|笔记本包|内胆包|电源适配器|充电器|替换|更换|"
    r"电脑支架|笔记本支架|扩展坞|笔记本电池|电脑电池|"
    r"耳机|\b(?:headphones?|earbuds?)\b|"
    r"\b(?:chargers?|adapters?|sleeves?|cases?|covers?|replacement|spare|parts?|"
    r"batter(?:y|ies)|screen\s+protectors?)\b", re.IGNORECASE,
)


def computer_family(goal: Optional[Goal]) -> Optional[str]:
    if goal is None:
        return None
    family = None
    for value in (goal.category, goal.keyword, goal.search_query):
        product = str(value or "")
        if ACCESSORY.search(product):
            return None
        if LAPTOP.search(product):
            return "laptop"
        if COMPUTER.search(product):
            family = "computer"
    return family


def matches_computer(item: Dict[str, Any], family: Optional[str]) -> bool:
    if family is None:
        return True
    title = str(item.get("title") or "")
    category = str(item.get("category") or "")
    # A complete laptop bundled with a charger remains a laptop.
    title = re.split(r"\bwith\b|附带|赠送", title, maxsplit=1, flags=re.IGNORECASE)[0]
    # Accessory titles often include the laptop model they are compatible with.
    if ACCESSORY.search(category) or ACCESSORY.search(title) or NON_PRODUCTS.search(title):
        return False
    if OTHER_PRODUCT.search(category):
        return False
    if re.search(r"记事本|笔记簿|笔记本子|\b(?:stationery|writing\s+pads?|journals?|diar(?:y|ies))\b", title + " " + category, re.IGNORECASE):
        return False
    if OTHER_PRODUCT.search(title) and not (LAPTOP.search(title) or COMPUTER.search(title)):
        return False
    text = title + " " + category
    return bool(LAPTOP.search(text) or (family == "computer" and COMPUTER.search(text)))


FAMILIES = {
    "phone": re.compile(r"手机|\b(?:smartphones?|cellphones?|iphones?\w*|pixel\s*\d+|galaxy\s*(?:s|z|a)\d+)\b", re.I),
    "tablet": re.compile(r"平板|\b(?:tablets?|ipads?\w*)\b", re.I),
    "camera": re.compile(r"相机|单反|微单|\b(?:cameras?|dslrs?|mirrorless)\b", re.I),
    "headphones": re.compile(r"耳机|\b(?:headphones?|earbuds?|headsets?|airpods?\w*)\b", re.I),
}
NON_PRODUCTS = re.compile(r"保护[壳套膜]|空[盒箱]|仅[盒箱]|耳罩|耳垫|收纳包|镜头盖|\b(?:case|cover|protector|box|packaging|earpads?|cushions?|replacement|parts?|broken|faulty)\b", re.I)


def filter_search_result(result: Dict[str, Any], goal: Optional[Goal]) -> Dict[str, Any]:
    family = computer_family(goal)
    if family is None and goal is not None:
        query = " ".join(str(value or "") for value in (goal.category, goal.keyword, goal.search_query))
        # An explicit accessory request must not be converted to a whole-device search.
        if not NON_PRODUCTS.search(query):
            family = next((key for key, pattern in FAMILIES.items() if pattern.search(query)), None)
    if family is None or not isinstance(result.get("items"), list):
        return result
    original = result["items"]
    def matches(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        if family in {"computer", "laptop"}:
            return matches_computer(item, family)
        title = re.split(r"\bwith\b|附带|赠送", str(item.get("title") or ""), maxsplit=1, flags=re.I)[0]
        text = title + " " + str(item.get("category") or "")
        return bool(FAMILIES[family].search(text) and not NON_PRODUCTS.search(text))
    items = [item for item in original if matches(item)]
    return {**result, "items":items, "candidate_count":len(items), "relevance_filter":{
        "family":family,"received":len(original),"kept":len(items),"removed":len(original)-len(items)}}
