"""优惠券与满减叠加优化器。

本模块只包含纯函数，不进行 IO，也没有外部依赖，不会访问网络或浏览器。
所有金额都以整数分（`*_cents`）处理，以避免浮点误差，并与项目其余代码保持一致。

问题定义见《docs/technical-design.md》第 3 节：给定必买商品、可选凑单商品、不可叠加的
满减档位（选择达到门槛的最高档）以及优惠券，寻找实付金额最低的组合。
同时必须明确最低实付方案额外购买了哪些商品，避免调用方把“多花钱”误解成
“省了钱”（参见 PRD 第 3.6 节反模式表）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Tuple,
)

# 凑单商品池超过此数量时，从精确动态规划切换到贪心近似算法
#（参见《docs/technical-design.md》第 3.2 节）。动态规划复杂度为 O(n * W)，限制 n 可以让 W
# 在异常输入下仍保持有界。
EXACT_ITEM_LIMIT = 20


@dataclass(frozen=True)
class Item:
    name: str
    price_cents: int
    wanted: bool = False  # True 表示用户原本就打算购买此商品。

    def __post_init__(self) -> None:
        if self.price_cents < 0:
            raise ValueError("price_cents must be non-negative: %s" % self.name)


@dataclass(frozen=True)
class FullReduce:
    threshold_cents: int
    discount_cents: int

    def __post_init__(self) -> None:
        if self.threshold_cents < 0 or self.discount_cents < 0:
            raise ValueError("full-reduce threshold/discount must be non-negative")


@dataclass(frozen=True)
class Coupon:
    kind: str  # "full_reduce" 或 "percent_off"
    value: int  # 满减金额（分），或折扣整数，例如 90 表示 9 折
    threshold_cents: int = 0
    cap_cents: Optional[int] = None

    def __post_init__(self) -> None:
        if self.kind not in {"full_reduce", "percent_off"}:
            raise ValueError("coupon kind must be full_reduce or percent_off")
        if self.kind == "percent_off" and not (0 < self.value <= 100):
            raise ValueError("percent_off value must be in (0, 100]")


@dataclass(frozen=True)
class Solution:
    label: str
    picked: List[Item]
    gross_cents: int
    reductions: List[Dict[str, Any]]
    paid_cents: int
    saved_cents: int
    wanted_value_cents: int
    extra_over_baseline_cents: int
    is_exact: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "picked": [
                {"name": item.name, "price_cents": item.price_cents, "wanted": item.wanted}
                for item in self.picked
            ],
            "gross_cents": self.gross_cents,
            "reductions": self.reductions,
            "paid_cents": self.paid_cents,
            "saved_cents": self.saved_cents,
            "wanted_value_cents": self.wanted_value_cents,
            "extra_over_baseline_cents": self.extra_over_baseline_cents,
            "is_exact": self.is_exact,
        }


def solve(
    must_buy: List[Item],
    fillers: Optional[List[Item]] = None,
    tiers: Optional[List[FullReduce]] = None,
    coupons: Optional[List[Coupon]] = None,
) -> List[Solution]:
    """返回按 `paid_cents` 升序排列的候选组合。

    结果始终包含“不凑单”基线，以及达到每个可达满减档位或优惠券门槛的
    最便宜凑单组合。调用方（Reporter）不能把该列表简化为“越便宜越好”：
    `paid_cents` 更高但包含 `wanted=True` 商品的组合仍可能是正确推荐，
    因此同时公开 `wanted_value_cents` 和 `extra_over_baseline_cents`。
    """
    fillers = list(fillers or [])
    tiers = sorted(tiers or [], key=lambda tier: tier.threshold_cents)
    coupons = list(coupons or [])
    base_cents = sum(item.price_cents for item in must_buy)
    is_exact = len(fillers) <= EXACT_ITEM_LIMIT
    reachable = _reachable_sums(fillers) if is_exact else {}

    candidates: List[Tuple[str, List[Item]]] = [("不凑单", [])]
    thresholds = [tier.threshold_cents for tier in tiers] + [
        coupon.threshold_cents for coupon in coupons if coupon.threshold_cents > 0
    ]
    for threshold_cents in sorted(set(thresholds)):
        needed = max(0, threshold_cents - base_cents)
        picked_fillers = _min_fillers_reaching(needed, fillers, reachable, is_exact)
        if picked_fillers is not None:
            candidates.append(("凑满 %s" % _yuan(threshold_cents), picked_fillers))

    solutions: List[Solution] = []
    seen_signatures: set = set()
    raw: List[Tuple[str, List[Item], int, int, List[Dict[str, Any]]]] = []
    for label, picked_fillers in candidates:
        gross = base_cents + sum(item.price_cents for item in picked_fillers)
        paid, reductions = _apply_discounts(gross, tiers, coupons)
        signature = (paid, tuple(sorted(item.name for item in picked_fillers)))
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        raw.append((label, picked_fillers, gross, paid, reductions))

    raw.sort(key=lambda entry: entry[3])
    baseline_paid = next((entry[3] for entry in raw if entry[0] == "不凑单"), raw[0][3])
    for label, picked_fillers, gross, paid, reductions in raw:
        picked = list(must_buy) + list(picked_fillers)
        solutions.append(
            Solution(
                label=label,
                picked=picked,
                gross_cents=gross,
                reductions=reductions,
                paid_cents=paid,
                saved_cents=gross - paid,
                wanted_value_cents=sum(item.price_cents for item in picked if item.wanted),
                extra_over_baseline_cents=paid - baseline_paid,
                is_exact=is_exact,
            )
        )
    return solutions


def _apply_discounts(
    gross_cents: int,
    tiers: List[FullReduce],
    coupons: List[Coupon],
) -> Tuple[int, List[Dict[str, Any]]]:
    """满减档位不可叠加，只取达到门槛的最高一档；优惠券在此基础上按给定顺序叠加。"""
    reductions: List[Dict[str, Any]] = []
    remaining = gross_cents
    best_tier = None
    for tier in tiers:
        if gross_cents >= tier.threshold_cents:
            best_tier = tier  # tiers 已按升序排列，因此最后一个匹配项生效。
    if best_tier is not None:
        remaining -= best_tier.discount_cents
        reductions.append({
            "type": "full_reduce",
            "threshold_cents": best_tier.threshold_cents,
            "discount_cents": best_tier.discount_cents,
        })
    for coupon in coupons:
        if gross_cents < coupon.threshold_cents:
            continue
        if coupon.kind == "full_reduce":
            discount = coupon.value
        else:
            discount = int(round(gross_cents * (100 - coupon.value) / 100))
            if coupon.cap_cents is not None:
                discount = min(discount, coupon.cap_cents)
        remaining -= discount
        reductions.append({
            "type": coupon.kind,
            "value": coupon.value,
            "threshold_cents": coupon.threshold_cents,
            "cap_cents": coupon.cap_cents,
            "discount_cents": discount,
        })
    return max(remaining, 0), reductions


def _reachable_sums(fillers: List[Item]) -> Dict[int, List[int]]:
    """通过基于凑单商品索引的 0/1 背包动态规划，精确计算可达子集和。

    返回 `{可达金额: 凑单商品索引}`。仅在 `len(fillers) <= EXACT_ITEM_LIMIT`
    时调用，调用方负责完成该检查。
    """
    reachable: Dict[int, List[int]] = {0: []}
    for index, item in enumerate(fillers):
        additions: Dict[int, List[int]] = {}
        for total, indices in reachable.items():
            new_total = total + item.price_cents
            if new_total not in reachable and new_total not in additions:
                additions[new_total] = indices + [index]
        reachable.update(additions)
    return reachable


def _min_fillers_reaching(
    needed_cents: int,
    fillers: List[Item],
    reachable: Dict[int, List[int]],
    is_exact: bool,
) -> Optional[List[Item]]:
    """返回总额不低于 needed_cents 的最便宜凑单子集；全部商品仍不可达时返回 None。"""
    if needed_cents <= 0:
        return []
    if is_exact:
        candidates = [total for total in reachable if total >= needed_cents]
        if not candidates:
            return None
        best_total = min(candidates)
        return [fillers[i] for i in reachable[best_total]]
    # 大规模凑单商品池使用贪心近似算法（《docs/technical-design.md》第 3.2 节）：
    # 若单件商品即可达到门槛，选择其中最便宜的一件；否则按价格从高到低累加，
    # 直到达到门槛。
    for item in sorted(fillers, key=lambda item: item.price_cents):
        if item.price_cents >= needed_cents:
            return [item]
    picked: List[Item] = []
    total = 0
    for item in sorted(fillers, key=lambda item: item.price_cents, reverse=True):
        if total >= needed_cents:
            break
        picked.append(item)
        total += item.price_cents
    return picked if total >= needed_cents else None


def _yuan(cents: int) -> str:
    return "¥%.2f" % (cents / 100)
