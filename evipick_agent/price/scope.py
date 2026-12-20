"""Price identity shared by history, monitors and adapters."""
from typing import (
    Any,
    Dict,
    Mapping,
)
import re

FIELDS = ("currency", "platform", "marketplace_id", "price_scope")

def price_context(item: Mapping[str, Any], source: str = "", **overrides: Any) -> Dict[str, str]:
    ebay = source in {"ebay_browse_api", "mock_ebay"}
    defaults = {
        "currency": "",
        "platform": "ebay" if ebay else "",
        "marketplace_id": "",
        "price_scope": "listing_price_excludes_shipping_and_checkout_adjustments" if ebay else "",
    }
    result = {key: str(overrides.get(key, item.get(key)) or defaults[key]).strip() for key in FIELDS}
    result["currency"] = result["currency"].upper()
    if result["currency"] and not re.fullmatch(r"[A-Z]{3}", result["currency"]):
        raise ValueError("currency must be a three-letter code")
    if any(len(value) > 120 for value in result.values()):
        raise ValueError("price context is too long")
    return result
