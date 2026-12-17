"""知乎口碑数据源（替代不可用的小红书 MCP）。

调用知乎站内搜索 API（api/v4/search_v3），需要浏览器登录 Cookie（环境变量 EVIPICK_ZHIHU_COOKIE）。
返回结构与小红书工具一致（items: note_id/title/text/url/captured_at），可直接复用现有规划与证据链路。
"""
from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List

from .xhs_mcp import XHSMCPError

_ZHIHU_SEARCH_URL = "https://www.zhihu.com/api/v4/search_v3"
_TAG_RE = re.compile(r"<[^>]+>")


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
    for entry in data:
        if not isinstance(entry, dict):
            continue
        obj = entry.get("object")
        if not isinstance(obj, dict):
            continue
        title = _clean_text(obj.get("title"))
        if not title and isinstance(obj.get("question"), dict):
            title = _clean_text(obj["question"].get("name"))
        text = _clean_text(obj.get("excerpt") or obj.get("content") or "")
        url = str(obj.get("url") or "").strip()
        if not url and isinstance(obj.get("question"), dict):
            qid = obj["question"].get("id")
            if qid:
                url = "https://www.zhihu.com/question/%s" % qid
        if url.startswith("/"):
            url = "https://www.zhihu.com" + url
        note_id = str(obj.get("id") or url)
        if not title and not text:
            continue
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


class ZhihuTools:
    """与 XHSMCPTools 接口兼容的知乎客户端（search_feeds / check_login_status）。"""

    def __init__(self, cookie: str = "", timeout_seconds: float = 15.0) -> None:
        self.cookie = cookie or os.environ.get("EVIPICK_ZHIHU_COOKIE", "").strip()
        self.timeout_seconds = timeout_seconds

    async def check_login_status(self) -> bool:
        return bool(self.cookie)

    def _fetch(self, keyword: str, limit: int) -> Any:
        query = urllib.parse.urlencode(
            {
                "t": "general",
                "q": keyword,
                "correction": 1,
                "offset": 0,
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

    async def search_feeds(
        self, keyword: str, max_notes: int = 10, _idempotency_key: str = ""
    ) -> Dict[str, Any]:
        del _idempotency_key
        if not self.cookie:
            raise XHSMCPError(
                "ZHIHU_NOT_LOGGED_IN: 需要设置环境变量 EVIPICK_ZHIHU_COOKIE（知乎浏览器登录 Cookie）",
                code="ZHIHU_NOT_LOGGED_IN",
            )
        limit = max(1, min(int(max_notes), 30))
        try:
            payload = self._fetch(keyword, limit)
        except Exception as exc:  # noqa: BLE001
            raise XHSMCPError("ZHIHU_SEARCH_ERROR: %s" % str(exc)[:200], code="ZHIHU_SEARCH_ERROR") from exc
        notes = parse_zhihu_search(payload, max_notes=limit)
        return {
            "items": notes,
            "total": len(notes),
            "keyword": keyword,
            "source": "zhihu_search",
        }


def register_zhihu_tools(registry: Any) -> None:
    """复用小红书工具注册（同名工具，客户端换成知乎）。"""
    from .xhs_mcp import register_xhs_tools

    register_xhs_tools(registry, client=ZhihuTools())
