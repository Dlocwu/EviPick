from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..commerce import COMMERCE_SEARCH, COMMERCE_SEARCH_MODELS, register_legacy_alias
from ..concurrency import async_thread_lock
from ..registry import ToolRegistry, ToolSpec


class XHSMCPError(RuntimeError):
    retryable = False

    def __init__(self, message: str, code: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code or str(message).split(":", 1)[0]


class XHSMCPTools:
    """连接本地运行的小红书 MCP 服务的轻量 JSON-RPC 客户端。"""

    def __init__(
        self,
        url: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        login_cache_seconds: Optional[float] = None,
    ) -> None:
        self.url = url or os.environ.get("EVIPICK_XHS_MCP_URL", "http://127.0.0.1:18060/mcp")
        self.timeout_seconds = timeout_seconds or float(os.environ.get("EVIPICK_XHS_MCP_TIMEOUT_SECONDS", "120"))
        self.login_cache_seconds = (
            float(os.environ.get("EVIPICK_XHS_LOGIN_CACHE_SECONDS", "60"))
            if login_cache_seconds is None
            else max(0.0, float(login_cache_seconds))
        )
        self._request_id = 0
        self._request_id_lock = threading.Lock()
        # MCP 服务只驱动一个浏览器页面。将完整搜索流程串行化，可避免并发智能体计划
        # 在另一个搜索仍等待或读取结果时改变该页面。
        self._browser_workflow_lock = threading.Lock()
        self._login_checked_at = 0.0

    async def search_feeds(
        self,
        keyword: str,
        max_notes: int = 12,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        del _idempotency_key
        async with async_thread_lock(self._browser_workflow_lock):
            return await self._search_feeds(keyword, max_notes)

    async def _search_feeds(self, keyword: str, max_notes: int) -> Dict[str, Any]:
        limit = max(1, min(int(max_notes), 30))
        await self._ensure_logged_in()
        raw = await self._call_tool("search_feeds", {"keyword": keyword})
        feeds = _find_feed_list(raw)[:limit]
        if not feeds:
            # 此版本 MCP 在登录 Cookie 过期时会返回成功的空列表。这里再次检查登录态，
            # 让调用方收到可操作的 NOT_LOGGED_IN 错误，而不是误导性的“没有帖子”结果。
            self._login_checked_at = 0.0
            await self._ensure_logged_in(force=True)
        captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        notes = []
        for feed in feeds:
            feed_id = str(_first(feed, "id", "feed_id", "note_id") or "").strip()
            token = str(_first(feed, "xsec_token", "xsecToken") or "").strip()
            if not feed_id:
                continue
            detail: Any = {}
            try:
                detail = await self._call_tool(
                    "get_feed_detail",
                    {"feed_id": feed_id, "xsec_token": token},
                )
            except XHSMCPError:
                # 只要具有真实 feed ID，搜索结果摘要仍可作为证据。
                detail = {}
            combined = _flatten_text({"search": feed, "detail": detail})
            url = _feed_url(feed_id, token)
            notes.append(
                {
                    "note_id": feed_id,
                    "title": _find_named_string(
                        detail,
                        ("title", "display_title", "displayTitle"),
                    ) or _find_named_string(
                        feed,
                        ("title", "display_title", "displayTitle"),
                    ),
                    "text": combined,
                    "url": url,
                    "captured_at": captured_at,
                }
            )
        return {"items": notes, "total": len(notes), "keyword": keyword, "source": "xiaohongshu_mcp"}

    async def _ensure_logged_in(self, force: bool = False) -> None:
        if (
            not force
            and self._login_checked_at > 0
            and time.monotonic() - self._login_checked_at <= self.login_cache_seconds
        ):
            return
        status = await self._call_tool("check_login_status", {})
        message = _flatten_text(status)
        if _looks_not_logged_in(message):
            raise XHSMCPError(
                "XHS_MCP_NOT_LOGGED_IN: %s" % message[:200],
                code="XHS_MCP_NOT_LOGGED_IN",
            )
        self._login_checked_at = time.monotonic()

    async def check_login_status(self) -> bool:
        """不使用搜索缓存，直接检查 MCP 的实时登录状态。"""
        self._login_checked_at = 0.0
        try:
            await self._ensure_logged_in(force=True)
        except XHSMCPError as exc:
            if exc.code == "XHS_MCP_NOT_LOGGED_IN":
                return False
            raise
        return True

    async def get_login_qrcode(self) -> Dict[str, Any]:
        """返回 MCP 内容块，以便 CLI 显示二维码图片。"""
        result = await self._call_tool("get_login_qrcode", {}, decode=False)
        if not isinstance(result, dict):
            raise XHSMCPError(
                "XHS_MCP_PROTOCOL_ERROR: login QR response has no content",
                code="XHS_MCP_PROTOCOL_ERROR",
            )
        return result

    async def _call_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        decode: bool = True,
    ) -> Any:
        with self._request_id_lock:
            self._request_id += 1
            request_id = self._request_id
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        try:
            response = await asyncio.to_thread(self._post, payload)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise XHSMCPError(
                "XHS_MCP_UNAVAILABLE: %s" % str(exc),
                code="XHS_MCP_UNAVAILABLE",
            ) from exc
        if isinstance(response, dict) and response.get("error"):
            message = _flatten_text(response["error"])
            if _looks_not_logged_in(message):
                raise XHSMCPError(
                    "XHS_MCP_NOT_LOGGED_IN: %s" % message[:200],
                    code="XHS_MCP_NOT_LOGGED_IN",
                )
            raise XHSMCPError(
                "XHS_MCP_ERROR: %s" % message[:240], code="XHS_MCP_ERROR"
            )
        result = response.get("result", response) if isinstance(response, dict) else response
        if isinstance(result, dict) and result.get("isError"):
            message = _flatten_text(result)
            if _looks_not_logged_in(message):
                raise XHSMCPError(
                    "XHS_MCP_NOT_LOGGED_IN: %s" % message[:200],
                    code="XHS_MCP_NOT_LOGGED_IN",
                )
            raise XHSMCPError(
                "XHS_MCP_ERROR: %s" % message[:240], code="XHS_MCP_ERROR"
            )
        return _decode_mcp_content(result) if decode else result

    def _post(self, payload: Dict[str, Any]) -> Any:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            body = response.read().decode("utf-8", errors="replace")
        if body.lstrip().startswith("data:"):
            events = [line[5:].strip() for line in body.splitlines() if line.startswith("data:")]
            body = events[-1] if events else "{}"
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise XHSMCPError(
                "XHS_MCP_PROTOCOL_ERROR: invalid JSON response",
                code="XHS_MCP_PROTOCOL_ERROR",
            ) from exc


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
                    {"title": str(note.get("title") or "小红书公开笔记"), "url": url}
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
        "source": "xiaohongshu_public_notes",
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
            "title": str(note.get("title") or "小红书公开笔记"),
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
        "source": "xiaohongshu_public_notes",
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
        allow_browser_fallback: bool = False,
        _idempotency_key: str = "",
    ) -> Dict[str, Any]:
        items: List[Dict[str, Any]] = []
        for index, model in enumerate(models[:3]):
            name = str(model.get("model", "")).strip()
            if not name or not model.get("evidence_urls"):
                continue
            args: Dict[str, Any] = {"keyword": name, "sort_by": "comment_score", "page_size": 8}
            if allow_browser_fallback:
                args["allow_browser_fallback"] = True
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
                item["xhs_model"] = name
                item["xhs_evidence_urls"] = list(model.get("evidence_urls", []))
                item["xhs_mention_count"] = model.get("mention_count")
                item["xhs_total_notes"] = model.get("total_notes")
                items.append(item)
        return {"items": items, "total": len(items), "source": "commerce_exact_model_search"}


def register_xhs_tools(registry: ToolRegistry, client: Optional[XHSMCPTools] = None) -> None:
    xhs = client or XHSMCPTools()
    model_search = CommerceModelSearchTools(registry)
    registry.register(ToolSpec("xhs_search_feeds", "搜索小红书公开笔记", xhs.search_feeds, ["keyword"], max_items={}))
    registry.register(ToolSpec("xhs_model_extract", "从笔记证据统计具体型号", extract_models, ["notes"], max_items={"notes": 30}))
    registry.register(ToolSpec("xhs_product_review", "整理指定商品的小红书口碑证据", build_product_review, ["notes", "product_name"], max_items={"notes": 30}))
    registry.register(ToolSpec(COMMERCE_SEARCH_MODELS, "按有证据的具体型号逐款查询当前商品源", model_search.search_models, ["models"], max_items={"models": 3}))
    register_legacy_alias(registry, "jd_search_models", COMMERCE_SEARCH_MODELS)


# 为使用旧平台绑定类名的调用方保留导入兼容性。
JDModelSearchTools = CommerceModelSearchTools


def _decode_mcp_content(value: Any) -> Any:
    if not isinstance(value, dict) or not isinstance(value.get("content"), list):
        return value
    decoded: List[Any] = []
    for block in value["content"]:
        if not isinstance(block, dict):
            continue
        text = block.get("text")
        if isinstance(text, str):
            try:
                decoded.append(json.loads(text))
            except json.JSONDecodeError:
                decoded.append(text)
    return decoded[0] if len(decoded) == 1 else decoded


def _find_feed_list(value: Any) -> List[Dict[str, Any]]:
    candidates: List[List[Dict[str, Any]]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            dicts = [item for item in node if isinstance(item, dict)]
            if dicts and any(_first(item, "id", "feed_id", "note_id") for item in dicts):
                candidates.append(dicts)
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for item in node.values():
                walk(item)

    walk(value)
    return max(candidates, key=len) if candidates else []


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
    ]
    found: List[str] = []
    for pattern in patterns:
        for match in re.finditer(pattern, normalized, re.IGNORECASE):
            name = re.sub(r"\s+", " ", match.group(0)).strip(" -，。；:：")
            name = _canonical_model(name)
            if len(name) >= 4 and name not in found:
                found.append(name)
    return found


def _canonical_model(name: str) -> str:
    name = re.sub(
        r"^(苹果|华为|小米|三星|荣耀|OPPO|vivo)\s+(?=[A-Za-z])",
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
    }
    lower = name.lower()
    known_brands = ("联想", "华硕", "机械革命", "苹果", "华为", "惠普", "戴尔", "小米", "三星", "oppo", "vivo", "荣耀")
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


def _flatten_text(value: Any) -> str:
    parts: List[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            parts.append(node)
        elif isinstance(node, dict):
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return " ".join(parts)


def _first(value: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if value.get(key) not in (None, ""):
            return value[key]
    return None


def _find_named_string(value: Any, keys: tuple) -> str:
    if isinstance(value, dict):
        for key in keys:
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        for child in value.values():
            found = _find_named_string(child, keys)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_named_string(child, keys)
            if found:
                return found
    return ""


def _feed_url(feed_id: str, token: str) -> str:
    base = "https://www.xiaohongshu.com/explore/%s" % urllib.parse.quote(feed_id, safe="")
    return base + ("?" + urllib.parse.urlencode({"xsec_token": token}) if token else "")


def _valid_url(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("https://", "http://"))


def _looks_not_logged_in(message: str) -> bool:
    lower = message.lower()
    return any(token in lower for token in ("未登录", "请登录", "扫码登录", "not logged", "login required"))
