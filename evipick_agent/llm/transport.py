from __future__ import annotations

import asyncio
import json
from typing import (
    Any,
    Callable,
    Dict,
    Optional,
)
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .schemas import LLMProviderError

Transport = Callable[[str, Dict[str, str], Dict[str, Any], float], Dict[str, Any]]


def default_transport(
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout_seconds: float,
) -> Dict[str, Any]:
    body = json.dumps(_sanitize_unicode(payload), ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers=headers, method="POST")
    with urlopen(request, timeout=timeout_seconds) as response:
        raw = response.read().decode("utf-8")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("provider returned a non-object JSON response")
    return value


def _sanitize_unicode(value: Any) -> Any:
    if isinstance(value, str):
        return value.encode("utf-8", errors="ignore").decode("utf-8")
    if isinstance(value, dict):
        return {key: _sanitize_unicode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_unicode(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_unicode(item) for item in value)
    return value


async def post_json(
    provider: str,
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout_seconds: float,
    transport: Optional[Transport] = None,
) -> Dict[str, Any]:
    sender = transport or default_transport
    try:
        return await asyncio.to_thread(sender, url, headers, payload, timeout_seconds)
    except HTTPError as exc:
        message = _http_error_message(exc)
        raise LLMProviderError(
            provider,
            message,
            status_code=exc.code,
            retryable=exc.code == 429 or exc.code >= 500,
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise LLMProviderError(provider, "network request failed", retryable=True) from exc
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise LLMProviderError(provider, "invalid provider response: %s" % exc) from exc


def _http_error_message(exc: HTTPError) -> str:
    # 异常中不得包含请求头或 API 密钥。
    try:
        raw = exc.read().decode("utf-8")[:500]
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            error = parsed.get("error", parsed)
            if isinstance(error, dict) and error.get("message"):
                return "HTTP %d: %s" % (exc.code, error["message"])
    except Exception:
        pass
    return "HTTP %d" % exc.code
