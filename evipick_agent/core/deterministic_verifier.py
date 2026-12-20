from __future__ import annotations

import re
from decimal import Decimal
from typing import Dict

from .evidence import EvidenceStore
from .models import (
    Answer,
    Issue,
    TimingScore,
    Verdict,
)


FORBIDDEN_PHRASES = [
    "销量第一",
    "好评如潮",
    "最受欢迎",
    "强烈推荐",
    "一定要买",
    "绝对值得",
    "全网最低",
]

UNSUPPORTED_GENERALIZATIONS = ["大家都推荐", "普遍认为", "所有人都", "全网都在推荐"]

TIMING_LABELS: Dict[TimingScore, str] = {
    TimingScore.BUY_NOW: "立即买",
    TimingScore.OK_TO_BUY: "可以买",
    TimingScore.WAIT: "建议等待",
    TimingScore.STRONGLY_WAIT: "强烈建议等待",
}


def _is_budget_restatement(text: str, start: int, end: int = 0) -> bool:
    """预算复述（如「预算（600 美元以内）」「600 美元以内」）不是商品报价，跳过价格溯源。"""
    window = text[max(0, start - 24):start].lower()
    if "预算" in window or "budget" in window:
        return True
    after = text[end:end + 8].lower() if end else ""
    return any(word in after for word in ("以内", "以下", "左右", "上下", "预算"))


_DIFFERENCE_HINTS = ("省", "便宜", "少花", "差价", "差", "低")


def _is_price_difference(
    text: str,
    start: int,
    end: int,
    cents: int,
    currency: str,
    evidence: EvidenceStore,
) -> bool:
    """「比某款省/便宜 300 元」这类价差是两款 evidence 价格之差，不是独立报价。"""
    before = text[max(0, start - 12):start]
    after = text[end:end + 8] if end else ""
    if not any(hint in before for hint in _DIFFERENCE_HINTS) and "预算" not in after:
        return False
    prices = sorted(
        amount
        for known_currency, amount in evidence.currency_prices
        if known_currency == currency and amount > 0
    )
    return any(
        high - low == cents
        for index, high in enumerate(prices)
        for low in prices[:index]
    )


class Verifier:
    def check(self, draft: Answer, evidence: EvidenceStore) -> Verdict:
        issues = []
        currencies = {
            "¥": "CNY", "￥": "CNY", "CNY": "CNY", "RMB": "CNY", "人民币": "CNY", "元": "CNY",
            "$": "USD", "US$": "USD", "USD": "USD", "美元": "USD", "美金": "USD",
            "€": "EUR", "EUR": "EUR", "欧元": "EUR", "£": "GBP", "GBP": "GBP", "英镑": "GBP",
            "HK$": "HKD", "HKD": "HKD", "港币": "HKD", "港元": "HKD",
            "A$": "AUD", "AUD": "AUD", "澳元": "AUD", "C$": "CAD", "CAD": "CAD", "加元": "CAD",
            "S$": "SGD", "SGD": "SGD", "新加坡元": "SGD", "CHF": "CHF", "PLN": "PLN",
        }
        markers = "|".join(re.escape(key) for key in sorted(currencies, key=len, reverse=True))
        number = r"[0-9]+(?:,[0-9]{3})*(?:\.[0-9]{1,2})?(?![0-9.])"
        pattern = re.compile(r"(?P<prefix>" + markers + r")\s*(?P<a>" + number +
                             r")|(?P<b>" + number + r")\s*(?P<suffix>" + markers + r")", re.I)
        facts = evidence.product_facts()
        # Track the nearest explicit product heading/URL. A quoted amount must
        # belong to that offer, including after a Markdown heading or table row.
        mentions = sorted((match.start(), sku) for sku, fact in facts.items()
                          for label in fact["labels"] if label
                          for match in re.finditer(re.escape(label), draft.text, re.IGNORECASE))
        for match in pattern.finditer(draft.text):
            if _is_budget_restatement(draft.text, match.start(), match.end()):
                continue
            marker = (match.group("prefix") or match.group("suffix")).upper()
            raw = match.group("a") or match.group("b")
            cents = int(Decimal(raw.replace(",", "")) * 100)
            currency = currencies[marker]
            traceable = (evidence.can_trace_currency_price(currency, cents) if evidence.currency_prices
                         else evidence.can_trace_price(cents))
            if not traceable:
                if _is_price_difference(
                    draft.text, match.start(), match.end(), cents, currency, evidence
                ):
                    continue
                issues.append(Issue("UNTRACEABLE_PRICE", "BLOCK", raw))
                continue
            # A source URL may follow the price in the same sentence/table row.
            left = max(draft.text.rfind(delimiter, 0, match.start()) for delimiter in ("\n", ";", "；")) + 1
            endings = [draft.text.find(delimiter, match.end()) for delimiter in ("\n", ";", "；")]
            right = min([position for position in endings if position >= 0] or [len(draft.text)])
            local = [(position, sku) for position, sku in mentions if left <= position < right]
            before = [(position, sku) for position, sku in local if position <= match.start()]
            subject_id = before[-1][1] if before else (local[0][1] if local else None)
            if subject_id is None:
                prior = [(position, sku) for position, sku in mentions if position < left]
                # A product heading can carry into subsequent lines of its block.
                last_blank = draft.text.rfind("\n\n", 0, match.start())
                if prior and prior[-1][0] > last_blank:
                    subject_id = prior[-1][1]
            if subject_id is not None:
                subject = facts[subject_id]
                if not any(amount == cents and known in {"", currency} for known, amount in subject["prices"]):
                    issues.append(Issue("PRODUCT_PRICE_MISMATCH", "BLOCK", raw))
            elif len(facts) > 1:
                issues.append(Issue("UNBOUND_PRODUCT_PRICE", "BLOCK", raw))
        for phrase in FORBIDDEN_PHRASES:
            if phrase in draft.text:
                issues.append(Issue("UNSUPPORTED_CLAIM", "REWRITE", phrase))
        for phrase in UNSUPPORTED_GENERALIZATIONS:
            if phrase in draft.text:
                issues.append(Issue("UNSUPPORTED_GENERALIZATION", "REWRITE", phrase))
        for url in re.findall(r"https?://[^\s，。；]+", draft.text):
            normalized = url.rstrip(")）]>}")
            if not evidence.can_trace_url(normalized):
                issues.append(Issue("UNTRACEABLE_SOURCE_URL", "BLOCK", normalized))
        if draft.timing_conclusion:
            if evidence.timing_score is None:
                issues.append(
                    Issue("UNTRACEABLE_TIMING_CONCLUSION", "BLOCK", draft.timing_conclusion.value)
                )
            elif draft.timing_conclusion != evidence.timing_score:
                issues.append(Issue("TIMING_CONFLICT", "BLOCK"))
        return Verdict(passed=not issues, issues=issues)
