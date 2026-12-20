"""知乎口碑数据源。

调用知乎站内搜索 API（api/v4/search_v3），需要浏览器登录 Cookie（环境变量 EVIPICK_ZHIHU_COOKIE）。
返回结构统一为 items: note_id/title/text/url/captured_at，供规划与证据链路复用。
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from typing import (
    Any,
    Dict,
    List,
    Optional,
)
from urllib.error import HTTPError, URLError

from ..core.commerce import COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS
from ..core.registry import ToolRegistry, ToolSpec

_ZHIHU_SEARCH_URL = "https://www.zhihu.com/api/v4/search_v3"
_ZHIHU_PAGE_SIZE = 20
_TAG_RE = re.compile(r"<[^>]+>")


class ZhihuError(RuntimeError):
    retryable = False

    def __init__(self, message: str, code: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code or str(message).split(":", 1)[0]


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = _TAG_RE.sub(" ", value)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_zhihu_search(payload: Any, max_notes: int = 10) -> List[Dict[str, Any]]:
    """把知乎 search_v3 返回解析成统一 note 结构。"""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    notes: List[Dict[str, Any]] = []
    seen = set()
    for entry in data:
        if not isinstance(entry, dict):
            continue
        obj = entry.get("object")
        if not isinstance(obj, dict):
            continue
        question = obj.get("question") if isinstance(obj.get("question"), dict) else {}
        title = _clean_text(obj.get("title")) or _clean_text(question.get("name"))
        text = _clean_text(obj.get("excerpt") or obj.get("content") or "")
        if not title and not text:
            continue
        url = _note_url(obj, question)
        note_id = str(obj.get("id") or url)
        key = note_id or url
        if key in seen or (url and url in seen):
            continue
        seen.add(key)
        if url:
            seen.add(url)
        notes.append(
            {
                "note_id": note_id,
                "title": title or "知乎回答",
                "text": ("%s %s" % (title, text)).strip(),
                "url": url,
                "captured_at": captured_at,
            }
        )
        if len(notes) >= max(1, int(max_notes)):
            break
    return notes


def _note_url(obj: Dict[str, Any], question: Dict[str, Any]) -> str:
    url = str(obj.get("url") or "").strip()
    if url:
        return _absolute_url(url)
    obj_type = str(obj.get("type") or "").lower()
    question_url = str(question.get("url") or "").strip()
    if question_url:
        return _absolute_url(question_url)
    qid = question.get("id")
    obj_id = obj.get("id")
    if obj_type == "answer" and qid and obj_id:
        return "https://www.zhihu.com/question/%s/answer/%s" % (qid, obj_id)
    if obj_type == "article" and obj_id:
        return "https://zhuanlan.zhihu.com/p/%s" % obj_id
    if qid:
        return "https://www.zhihu.com/question/%s" % qid
    if obj_type == "answer" and obj_id:
        return "https://www.zhihu.com/answer/%s" % obj_id
    return ""


def _absolute_url(url: str) -> str:
    if url.startswith("/"):
        return "https://www.zhihu.com" + url
    return url


class ZhihuTools:
    """知乎口碑客户端（search_feeds / check_login_status）。"""

    def __init__(
        self,
        cookie: str = "",
        timeout_seconds: float = 15.0,
        retry_attempts: int = 2,
        retry_delay_seconds: float = 0.5,
    ) -> None:
        self.cookie = cookie or os.environ.get("EVIPICK_ZHIHU_COOKIE", "").strip()
        self.timeout_seconds = timeout_seconds
        self.retry_attempts = max(1, int(retry_attempts))
        self.retry_delay_seconds = max(0.0, float(retry_delay_seconds))

    async def check_login_status(self) -> bool:
        return bool(self.cookie)

    def _fetch(self, keyword: str, limit: int, offset: int = 0) -> Any:
        query = urllib.parse.urlencode(
            {
                "t": "general",
                "q": keyword,
                "correction": 1,
                "offset": offset,
                "limit": limit,
                "lc_idx": 0,
                "show_all_topics": 0,
            }
        )
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "x-api-version": "3.0.76",
            "x-app-za": "OS=Web",
        }
        if self.cookie:
            headers["Cookie"] = self.cookie
        request = urllib.request.Request(
            "%s?%s" % (_ZHIHU_SEARCH_URL, query), headers=headers
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            body = response.read().decode("utf-8", errors="replace")
        return json.loads(body)

    async def _fetch_page(self, keyword: str, limit: int, offset: int) -> Any:
        last_error: Optional[Exception] = None
        for attempt in range(1, self.retry_attempts + 1):
            try:
                payload = await asyncio.to_thread(self._fetch, keyword, limit, offset)
            except ZhihuError:
                raise
            except HTTPError as exc:
                if exc.code in {401, 403}:
                    raise ZhihuError(
                        "ZHIHU_NOT_LOGGED_IN: 知乎登录 Cookie 可能已失效，请更新 EVIPICK_ZHIHU_COOKIE",
                        code="ZHIHU_NOT_LOGGED_IN",
                    ) from exc
                last_error = exc
                if exc.code not in {429, 500, 502, 503, 504} or attempt >= self.retry_attempts:
                    break
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt >= self.retry_attempts:
                    break
            except (ValueError, TypeError) as exc:
                raise ZhihuError(
                    "ZHIHU_SEARCH_ERROR: 知乎返回内容无法解析",
                    code="ZHIHU_SEARCH_ERROR",
                ) from exc
            else:
                error_code = _payload_error_code(payload)
                if error_code in {401, 403}:
                    raise ZhihuError(
                        "ZHIHU_NOT_LOGGED_IN: 知乎登录 Cookie 可能已失效，请更新 EVIPICK_ZHIHU_COOKIE",
                        code="ZHIHU_NOT_LOGGED_IN",
                    )
                if error_code is not None:
                    raise ZhihuError(
                        "ZHIHU_SEARCH_ERROR: 知乎接口返回错误 %s" % error_code,
                        code="ZHIHU_SEARCH_ERROR",
                    )
                return payload
            if attempt < self.retry_attempts:
                await asyncio.sleep(self.retry_delay_seconds * attempt)
        raise ZhihuError(
            "ZHIHU_SEARCH_ERROR: %s" % str(last_error or "未知错误")[:200],
            code="ZHIHU_SEARCH_ERROR",
        )

    async def search_feeds(
        self, keyword: str, max_notes: int = 10, _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        del _idempotency_key
        if not self.cookie:
            raise ZhihuError(
                "ZHIHU_NOT_LOGGED_IN: 需要设置环境变量 EVIPICK_ZHIHU_COOKIE（知乎浏览器登录 Cookie）",
                code="ZHIHU_NOT_LOGGED_IN",
            )
        clean_keyword = str(keyword or "").strip()
        if not clean_keyword:
            raise ZhihuError("ZHIHU_SEARCH_ERROR: 搜索关键词不能为空", code="ZHIHU_SEARCH_ERROR")
        limit = max(1, min(int(max_notes), 30))
        notes: List[Dict[str, Any]] = []
        seen = set()
        offset = 0
        while len(notes) < limit:
            page_size = min(_ZHIHU_PAGE_SIZE, limit - len(notes))
            payload = await self._fetch_page(clean_keyword, page_size, offset)
            page_notes = parse_zhihu_search(payload, max_notes=page_size)
            added = 0
            for note in page_notes:
                key = note.get("note_id") or note.get("url")
                if key in seen:
                    continue
                seen.add(key)
                notes.append(note)
                added += 1
                if len(notes) >= limit:
                    break
            if not page_notes or added == 0 or _search_is_end(payload, page_size):
                break
            offset += len(page_notes)
        return {
            "items": notes,
            "total": len(notes),
            "keyword": clean_keyword,
            "source": "zhihu_search",
        }


def _payload_error_code(payload: Any) -> Optional[int]:
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return code if isinstance(code, int) else None


def _search_is_end(payload: Any, page_size: int) -> bool:
    if not isinstance(payload, dict):
        return True
    paging = payload.get("paging")
    if isinstance(paging, dict) and paging.get("is_end") is True:
        return True
    data = payload.get("data")
    return isinstance(data, list) and len(data) < page_size


async def extract_models(
    notes: List[Dict[str, Any]],
    top_k: int = 3,
    _idempotency_key: str = "",
) -> Dict[str, Any]:
    del _idempotency_key
    mentions: Dict[str, set] = defaultdict(set)
    urls: Dict[str, List[str]] = defaultdict(list)
    posts: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    captured: Dict[str, str] = {}
    canonical_names: Dict[str, str] = {}
    valid_notes = [note for note in notes if isinstance(note, dict) and _valid_url(note.get("url"))]
    for note in valid_notes:
        note_id = str(note.get("note_id") or note["url"])
        text = "%s %s" % (note.get("title", ""), note.get("text", ""))
        for extracted_model in _model_names(text):
            model = canonical_names.setdefault(extracted_model.casefold(), extracted_model)
            mentions[model].add(note_id)
            url = str(note["url"])
            if url not in urls[model]:
                urls[model].append(url)
                posts[model].append(
                    {"title": str(note.get("title") or "知乎公开回答"), "url": url}
                )
            captured[model] = str(note.get("captured_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"))
    ranked = sorted(mentions, key=lambda name: (-len(mentions[name]), name.lower()))[: max(1, min(int(top_k), 10))]
    models = [
        {
            "model": name,
            "mention_count": len(mentions[name]),
            "total_notes": len(valid_notes),
            "evidence_urls": urls[name][:3],
            "evidence_posts": posts[name][:3],
            "captured_at": captured[name],
        }
        for name in ranked
        if urls[name]
    ]
    latest_capture = max(captured.values()) if captured else datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {
        "models": models,
        "total_notes": len(valid_notes),
        "captured_at": latest_capture,
        "source": "zhihu_public_answers",
    }


async def build_product_review(
    notes: List[Dict[str, Any]],
    product_name: str,
    _idempotency_key: str = "",
) -> Dict[str, Any]:
    """为一个已选商品构建带引用的证据，不限制商品品类。"""
    del _idempotency_key
    name = str(product_name).strip()
    if not name:
        raise ValueError("product_name is required")
    valid_notes = [
        note
        for note in notes
        if isinstance(note, dict) and _valid_url(note.get("url"))
    ][:20]
    urls = list(dict.fromkeys(str(note["url"]) for note in valid_notes))
    posts = [
        {
            "title": str(note.get("title") or "知乎公开回答"),
            "url": str(note["url"]),
        }
        for note in valid_notes
    ]
    captured = [str(note.get("captured_at")) for note in valid_notes if note.get("captured_at")]
    models = []
    if urls:
        models.append(
            {
                "model": name,
                "mention_count": len(valid_notes),
                "total_notes": len(valid_notes),
                "evidence_urls": urls[:5],
                "evidence_posts": posts[:5],
                "captured_at": max(captured) if captured else datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "review_target": True,
            }
        )
    return {
        "models": models,
        "total_notes": len(valid_notes),
        "captured_at": max(captured) if captured else datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "zhihu_public_answers",
    }


class CommerceModelSearchTools:
    def __init__(self, registry: ToolRegistry) -> None:
        spec = registry.get(COMMERCE_SEARCH)
        if spec is None:
            raise ValueError("commerce_search must be registered before commerce_search_models")
        self._search = spec.handler

    async def search_models(
        self,
        models: List[Dict[str, Any]],
        price_min: Optional[int] = None,
        price_max: Optional[int] = None,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        items: List[Dict[str, Any]] = []
        for index, model in enumerate(models[:3]):
            name = str(model.get("model", "")).strip()
            if not name or not model.get("evidence_urls"):
                continue
            args: Dict[str, Any] = {"keyword": name, "sort_by": "comment_score", "page_size": 8}
            if isinstance(price_min, int):
                args["price_min"] = price_min
            if isinstance(price_max, int):
                args["price_max"] = price_max
            result = await self._search(_idempotency_key="%s-%d" % (_idempotency_key, index), **args)
            candidates = result.get("items", [])
            matched = next(
                (candidate for candidate in candidates if _matches_model(name, candidate.get("title"))),
                None,
            )
            if matched:
                item = dict(matched)
                item["zhihu_model"] = name
                item["zhihu_evidence_urls"] = list(model.get("evidence_urls", []))
                item["zhihu_mention_count"] = model.get("mention_count")
                item["zhihu_total_notes"] = model.get("total_notes")
                items.append(item)
        return {"items": items, "total": len(items), "source": "commerce_exact_model_search"}


def register_zhihu_tools(registry: ToolRegistry, client: Optional[ZhihuTools] = None) -> None:
    zhihu = client or ZhihuTools()
    model_search = CommerceModelSearchTools(registry)
    registry.register(ToolSpec("zhihu_search_feeds", "搜索知乎公开问答", zhihu.search_feeds, ["keyword"], max_items={}))
    registry.register(ToolSpec("zhihu_model_extract", "从知乎回答证据统计具体型号", extract_models, ["notes"], max_items={"notes": 30}))
    registry.register(ToolSpec("zhihu_product_review", "整理指定商品的知乎口碑证据", build_product_review, ["notes", "product_name"], max_items={"notes": 30}))
    registry.register(ToolSpec(COMMERCE_SEARCH_MODELS, "按有证据的具体型号逐款查询当前商品源", model_search.search_models, ["models"], max_items={"models": 3}))


def _model_names(text: str) -> List[str]:
    normalized = re.sub(r"\s+", " ", text)
    patterns = [
        r"(?:联想\s*)?(?:拯救者|小新|ThinkPad)\s*[A-Za-z]?[A-Za-z0-9]{2,}(?:\s*(?:Pro|Plus|Air|Max|至尊版|酷睿版|锐龙版))?",
        r"(?:华硕\s*)?(?:天选|ROG|灵耀|无畏)\s*[A-Za-z0-9+.-]{1,12}(?:\s*(?:Pro|Plus|Air|Max))?",
        r"(?:机械革命\s*)?(?:极光|蛟龙|旷世|翼龙)\s*[A-Za-z0-9+.-]{1,12}",
        r"(?:苹果\s*)?MacBook\s+(?:Air|Pro)\s*(?:M[1-9](?:\s*(?:Pro|Max))?|\d{2}(?:英寸)?)?",
        r"(?:华为\s*)?MateBook\s*[A-Za-z0-9+.-]{1,12}(?:\s*(?:Pro|Plus|Air|Max))?",
        r"(?:惠普\s*)?(?:暗影精灵|战66|星Book)\s*[A-Za-z0-9+.-]{0,12}",
        r"(?:戴尔\s*)?(?:游匣|灵越|XPS|外星人)\s*[A-Za-z0-9+.-]{1,12}",
        r"(?:苹果\s*)?iPhone\s*(?:\d{1,2}(?:\s*(?:Pro Max|Pro Plus|Pro|Plus|mini|e|Air))?|Air|SE|Duo)",
        r"(?:苹果\s*)?iPad\s*(?:Pro|Air|mini)?\s*(?:M\d)?",
        r"(?:苹果\s*)?AirPods\s*(?:Pro\s*\d?|Max|Studio)?",
        r"(?:苹果\s*)?Apple\s*Watch\s*(?:Series\s*\d{1,2}|Ultra\s*\d?|SE)?",
        r"(?:华为\s*)?(?:Mate\s*(?:XT|X\d?|\d{1,2})(?:\s*(?:Pro Max|Pro|Plus|Ultra|RS))?|Pura\s*\d{1,2}(?:\s*(?:Pro Max|Pro|Ultra))?|nova\s*\d{1,2}(?:\s*(?:Pro|Ultra))?)",
        r"(?:小米|Redmi|红米)\s*(?:Note\s*)?\d{1,2}(?:\s*(?:Pro Max|Pro|Plus|Ultra))?",
        r"(?:OPPO\s*)?Find\s*[XN]\d?(?:\s*(?:Pro|Ultra|Max))?",
        r"(?:vivo\s*)?X\d{2,3}(?:\s*(?:Pro Max|Pro|Ultra|s))?",
        r"(?:荣耀\s*)?Magic\s*\d(?:\s*(?:Pro|Ultimate|RSR))?",
        r"(?:三星\s*)?Galaxy\s*[SZA]\d{1,2}(?:\s*(?:Ultra|Plus|FE))?",
        r"(?:索尼\s*)?(?:WH|WF)-?\d{3,4}[A-Za-z]{1,3}\d{0,2}",
        r"(?:索尼\s*)?(?:WH|WF)-?[A-Za-z]{1,2}\d{3,4}[A-Za-z]?",
        r"(?:Bose\s*)?(?:QC\s*(?:Ultra|45|35|25|Earbuds(?:\s*II)?)|QuietComfort\s*(?:Ultra|45|35|25))",
        r"(?:森海塞尔\s*)?Momentum\s*(?:True Wireless\s*[1-4]?|[1-4])",
        r"(?:索尼\s*)?(?:A7\s*[MRC]\d?|A7\s*[23]|A6\d{3}|ZV-?E?\d{1,2})",
        r"(?:佳能\s*|Canon\s*)(?:EOS\s*)?(?:R\d{1,2}(?:\s*Mark\s*II)?|M\d{2}(?:\s*Mark\s*II)?)",
        r"(?:尼康\s*|Nikon\s*)(?:Z\s?\d{1,2}(?:\s*II)?|Z\s?[fFcC])",
        r"(?:富士\s*|Fujifilm\s*)X-?(?:T|S|A)\d{1,2}",
        r"(?:大疆\s*|DJI\s*)?(?:Osmo\s*Pocket\s*\d|Mavic\s*\d(?:\s*Pro)?)",
        r"(?:大疆\s*|DJI\s*)(?:Mini\s*\d(?:\s*Pro)?|Air\s*\dS?)",
        r"(?:戴森\s*|Dyson\s*)(?:V\d{1,2}|HD\d{2}|Supersonic|Airwrap)",
        r"(?:索尼\s*)?(?:PlayStation\s*[45]|PS5)",
        r"(?:任天堂\s*)?Switch\s*(?:OLED|Lite|2)",
        r"(?:微软\s*)?Xbox\s*Series\s*[XS]",
    ]
    found: List[str] = []
    for pattern in patterns:
        for match in re.finditer(pattern, normalized, re.IGNORECASE):
            name = re.sub(r"\s+", " ", match.group(0)).strip(" -，。；:：")
            name = _canonical_model(name)
            if len(name) >= 3 and name not in found:
                found.append(name)
    return found


def _canonical_model(name: str) -> str:
    name = re.sub(
        r"^(苹果|华为|小米|三星|荣耀|OPPO|vivo|索尼|佳能|尼康|富士|大疆|戴森|任天堂)\s+(?=[A-Za-z])",
        r"\1",
        name,
    )
    prefixes = {
        "拯救者": "联想",
        "小新": "联想",
        "thinkpad": "联想",
        "天选": "华硕",
        "rog": "华硕",
        "灵耀": "华硕",
        "无畏": "华硕",
        "极光": "机械革命",
        "蛟龙": "机械革命",
        "旷世": "机械革命",
        "翼龙": "机械革命",
        "macbook": "苹果",
        "matebook": "华为",
        "暗影精灵": "惠普",
        "战66": "惠普",
        "星book": "惠普",
        "游匣": "戴尔",
        "灵越": "戴尔",
        "xps": "戴尔",
        "外星人": "戴尔",
        "iphone": "苹果",
        "ipad": "苹果",
        "airpods": "苹果",
        "apple watch": "苹果",
        "mate": "华为",
        "pura": "华为",
        "nova": "华为",
        "redmi": "小米",
        "红米": "小米",
        "find": "OPPO",
        "magic": "荣耀",
        "galaxy": "三星",
        "wh-": "索尼",
        "wf-": "索尼",
        "a7": "索尼",
        "a6": "索尼",
        "zv": "索尼",
        "playstation": "索尼",
        "ps5": "索尼",
        "eos": "佳能",
        "osmo": "大疆",
        "mavic": "大疆",
        "dyson": "戴森",
        "qc": "Bose ",
        "quietcomfort": "Bose ",
        "momentum": "森海塞尔",
        "switch": "任天堂",
        "xbox": "微软",
    }
    lower = name.lower()
    known_brands = (
        "联想", "华硕", "机械革命", "苹果", "华为", "惠普", "戴尔", "小米", "三星",
        "oppo", "vivo", "荣耀", "索尼", "佳能", "尼康", "富士", "大疆", "戴森",
        "任天堂", "微软", "bose", "森海塞尔", "sony", "canon", "nikon", "fujifilm",
        "dji", "dyson", "nintendo", "sennheiser",
    )
    if not lower.startswith(known_brands):
        for product_line, brand in prefixes.items():
            if lower.startswith(product_line):
                return brand + name
    return name


def _matches_model(model: str, title: Any) -> bool:
    candidate = str(title or "").lower().replace(" ", "")
    normalized_model = model.lower().replace(" ", "")
    product_lines = (
        "拯救者", "小新", "thinkpad", "天选", "rog", "灵耀", "无畏",
        "极光", "蛟龙", "旷世", "翼龙", "macbook", "matebook",
        "暗影精灵", "战66", "星book", "游匣", "灵越", "xps", "外星人",
    )
    signatures = re.findall(r"[a-z]*\d[a-z0-9+.-]*", normalized_model)
    signatures.extend(line for line in product_lines if line in normalized_model)
    return bool(signatures) and any(signature in candidate for signature in signatures)


def _valid_url(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("https://", "http://"))
