"""Price identity shared by history, monitors and adapters."""
from typing import Any, Dict, Mapping
import re

FIELDS = ("currency", "platform", "marketplace_id", "price_scope")

def price_context(item: Mapping[str, Any], source: str = "", **overrides: Any) -> Dict[str, str]:
    jd = source.startswith(("jd_", "mock_jd", "ant_planet"))
    ebay = source == "ebay_browse_api"
    defaults = {
        "currency": "CNY" if jd else "",
        "platform": "ebay" if ebay else ("jd" if jd else ""),
        "marketplace_id": "",
        "price_scope": ("listing_price_excludes_shipping_and_checkout_adjustments" if ebay else
                        "search_page_display_price" if source in {"jd_browser", "jd_search_page"} else
                        "reference_price" if jd else ""),
    }
    result = {key: str(overrides.get(key, item.get(key)) or defaults[key]).strip() for key in FIELDS}
    result["currency"] = result["currency"].upper()
    if result["currency"] and not re.fullmatch(r"[A-Z]{3}", result["currency"]):
        raise ValueError("currency must be a three-letter code")
    if any(len(value) > 120 for value in result.values()):
        raise ValueError("price context is too long")
    return result
