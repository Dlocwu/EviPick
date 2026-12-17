"""ZOL 中关村在线公开点评数据源（无需登录，替代小红书/知乎）。

流程：ZOL 站内搜索关键词 → 匹配产品详情页 → 提取点评页 → 解析真实用户点评。
无点评结果时回退到百度资讯搜索（评测文章标题 + 摘要）。
返回结构与小红书工具一致（items: note_id/title/text/url/captured_at）。
"""
from __future__ import annotations

import html
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .xhs_mcp import XHSMCPError

_ZOL_SEARCH_URL = "https://search.zol.com.cn/s/all.php?kword="
_BING_RSS_URL = "https://cn.bing.com/search?format=rss&q="
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
_HEADERS = {
    "User-Agent": _UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "close",
}
_TAG_RE = re.compile(r"<[^>]+>")
_PRODUCT_LINK_RE = re.compile(
    r'<a[^>]+href="((?:https?:)?//detail\.zol\.com\.cn/[a-z_]+/index(\d+)\.shtml)"[^>]*>(.*?)</a>',
    re.S | re.I,
)
_REVIEW_LINK_RE = re.compile(r'href="((?:https?:)?//detail\.zol\.com\.cn)?(/[^"]*/review\.shtml)"', re.I)


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<!--.*?-->", " ", value, flags=re.S)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_url(url: str) -> str:
    url = html.unescape(url.strip())
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return "https://detail.zol.com.cn" + url
    return url


def _keyword_tokens(keyword: str) -> List[str]:
    text = re.sub(r"\s+", " ", str(keyword or "")).strip().lower()
    tokens = [token for token in re.split(r"[\s,，。;；/|+]+", text) if token]
    # 去掉泛化后缀词，避免“推荐/手机”等稀释匹配度
    stop = {"推荐", "评测", "口碑", "怎么样", "好不好", "手机", "笔记本", "电脑", "数码", "3c"}
    meaningful = [token for token in tokens if token not in stop]
    return meaningful or tokens


def parse_zol_search(html_text: str) -> List[Dict[str, str]]:
    """解析 ZOL 搜索结果页中的产品详情链接。"""
    seen = set()
    products: List[Dict[str, str]] = []
    for match in _PRODUCT_LINK_RE.finditer(html_text):
        url = _normalize_url(match.group(1))
        if "/series/" in url or url in seen:
            continue
        title = _clean(match.group(3))
        if not title:
            continue
        seen.add(url)
        products.append({"title": title, "url": url, "product_id": match.group(2)})
    return products


def pick_zol_product(keyword: str, products: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """按关键词覆盖度挑选最匹配的单个产品；型号数字/字母必须命中。"""
    if not products:
        return None
    tokens = _keyword_tokens(keyword)
    if not tokens:
        return products[0]
    model_tokens = [token for token in tokens if re.search(r"[a-z0-9]", token)]

    def best_of(candidates: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
        if not candidates:
            return None
        # 越短越精确（避免命中系列汇总页或更高配版本）
        return min(candidates, key=lambda product: len(product["title"]))

    full_matches = [
        product
        for product in products
        if all(token in product["title"].lower() for token in tokens)
    ]
    if full_matches:
        return best_of(full_matches)
    if model_tokens:
        model_matches = [
            product
            for product in products
            if all(token in product["title"].lower() for token in model_tokens)
        ]
        if model_matches:
            return best_of(model_matches)
    return None


def parse_zol_review_url(html_text: str) -> str:
    """从产品详情页 HTML 中提取点评页链接。"""
    match = _REVIEW_LINK_RE.search(html_text)
    if not match:
        return ""
    return _normalize_url(match.group(2))


def parse_zol_reviews(html_text: str, max_items: int = 12) -> List[Dict[str, str]]:
    """解析点评页中的用户点评条目。"""
    reviews: List[Dict[str, str]] = []
    for block in html_text.split('<div class="comments-item">')[1:]:
        name_match = re.search(r'class="name"[^>]*>(.*?)</a>', block, re.S)
        words_match = re.search(
            r'<div class="words-article">(.*?)</div>', block, re.S
        )
        date_match = re.search(
            r'<span class="date"[^>]*>(.*?)</span>', block, re.S
        )
        rid_match = re.search(r'data-rid="(\d+)"', block)
        content = _clean(words_match.group(1)) if words_match else ""
        content = re.sub(r"^[\s\u200b]+|[\s\u200b]+$", "", content)
        if len(content) < 6:
            continue
        user = _clean(name_match.group(1)) if name_match else "匿名用户"
        date_text = _clean(date_match.group(1)) if date_match else ""
        date_text = re.sub(r"^发表于[:：]\s*", "", date_text)
        reviews.append(
            {
                "user": user or "匿名用户",
                "date": date_text,
                "content": content,
                "rid": rid_match.group(1) if rid_match else "",
            }
        )
        if len(reviews) >= max(1, int(max_items)):
            break
    return reviews


def parse_bing_rss(xml_text: str, max_items: int = 10) -> List[Dict[str, str]]:
    """解析 Bing RSS 搜索结果（标题 + 摘要 + 链接）。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    news: List[Dict[str, str]] = []
    seen = set()
    for item in root.findall(".//item"):
        title = _clean(item.findtext("title") or "")
        url = (item.findtext("link") or "").strip()
        snippet = _clean(item.findtext("description") or "")[:300]
        if not title or not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        news.append({"title": title, "url": url, "snippet": snippet})
        if len(news) >= max(1, int(max_items)):
            break
    return news


class ZolTools:
    """与 XHSMCPTools 接口兼容的公开口碑客户端（search_feeds / check_login_status）。"""

    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self.timeout_seconds = timeout_seconds

    async def check_login_status(self) -> bool:
        return True

    def _get(self, url: str) -> str:
        last_error: Optional[Exception] = None
        for _ in range(2):
            try:
                request = urllib.request.Request(url, headers=_HEADERS)
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    return _decode(response.read())
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                time.sleep(0.5)
        raise last_error if last_error is not None else RuntimeError("request failed")

    def _zol_review_notes(self, keyword: str, max_notes: int) -> List[Dict[str, Any]]:
        search_html = self._get(_ZOL_SEARCH_URL + urllib.parse.quote(keyword))
        product = pick_zol_product(keyword, parse_zol_search(search_html))
        if not product:
            return []
        detail_html = self._get(product["url"])
        review_url = parse_zol_review_url(detail_html)
        if not review_url:
            return []
        review_html = self._get(review_url)
        reviews = parse_zol_reviews(review_html, max_items=max_notes)
        captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        notes: List[Dict[str, Any]] = []
        for index, review in enumerate(reviews):
            rid = review.get("rid") or str(index)
            date_part = "（%s）" % review["date"] if review.get("date") else ""
            notes.append(
                {
                    "note_id": "zol-%s-%s" % (product["product_id"], rid),
                    "title": "%s 用户点评" % product["title"],
                    "text": "%s 用户点评：%s%s"
                    % (product["title"], review["content"], date_part),
                    "url": "%s#comment-%s" % (review_url, rid),
                    "captured_at": captured_at,
                }
            )
        return notes

    def _bing_web_notes(self, keyword: str, max_notes: int) -> List[Dict[str, Any]]:
        query = urllib.parse.quote("%s 评测 优缺点 口碑" % keyword)
        news = parse_bing_rss(self._get(_BING_RSS_URL + query), max_items=max_notes)
        tokens = _keyword_tokens(keyword)
        if tokens:
            relevant = [
                item
                for item in news
                if all(
                    token in (item["title"] + " " + item.get("snippet", "")).lower()
                    for token in tokens
                )
            ]
            if relevant:
                news = relevant
        captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return [
            {
                "note_id": "bing-web-%d" % index,
                "title": item["title"],
                "text": ("%s %s" % (item["title"], item.get("snippet", ""))).strip(),
                "url": item["url"],
                "captured_at": captured_at,
            }
            for index, item in enumerate(news)
        ]

    async def search_feeds(
        self, keyword: str, max_notes: int = 10, _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        del _idempotency_key
        limit = max(1, min(int(max_notes), 30))
        errors: List[str] = []
        notes: List[Dict[str, Any]] = []
        source = "zol_reviews"
        try:
            notes = self._zol_review_notes(keyword, limit)
        except Exception as exc:  # noqa: BLE001
            errors.append("zol:%s" % type(exc).__name__)
        if not notes:
            source = "bing_web"
            try:
                notes = self._bing_web_notes(keyword, limit)
            except Exception as exc:  # noqa: BLE001
                errors.append("bing:%s" % type(exc).__name__)
        if not notes and errors:
            raise XHSMCPError(
                "ZOL_SEARCH_ERROR: %s" % ",".join(errors),
                code="ZOL_SEARCH_ERROR",
            )
        return {
            "items": notes,
            "total": len(notes),
            "keyword": keyword,
            "source": source,
        }


def register_zol_tools(registry: Any) -> None:
    """复用小红书工具注册（同名工具，客户端换成 ZOL 公开点评）。"""
    from .xhs_mcp import register_xhs_tools

    register_xhs_tools(registry, client=ZolTools())
