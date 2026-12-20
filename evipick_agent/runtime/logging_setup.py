from __future__ import annotations

import json
import logging
import sys
from typing import Any, Dict


LOGGER_NAME = "evipick"

_root_logger = logging.getLogger(LOGGER_NAME)
if not _root_logger.handlers:
    _root_logger.addHandler(logging.NullHandler())
_root_logger.propagate = False


def configure_logging(verbose: bool = False) -> None:
    """配置关键生命周期日志；详细模式会增加请求级信息。"""
    logger = logging.getLogger(LOGGER_NAME)
    logger.handlers = [item for item in logger.handlers if not isinstance(item, logging.NullHandler)]
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s", "%H:%M:%S")
        )
        logger.addHandler(handler)
        logger.propagate = False
    set_verbose(verbose)


def set_verbose(enabled: bool) -> None:
    logging.getLogger(LOGGER_NAME).setLevel(logging.DEBUG if enabled else logging.INFO)


def logger(component: str) -> logging.Logger:
    return logging.getLogger("%s.%s" % (LOGGER_NAME, component))


def compact(value: Any, limit: int = 500) -> str:
    """紧凑渲染日志字段，并遮蔽常见的敏感键。"""
    rendered = json.dumps(_redact(value), ensure_ascii=False, separators=(",", ":"), default=str)
    return rendered if len(rendered) <= limit else rendered[:limit] + "…"


def sanitize_text(value: str) -> str:
    """移除无法编码为 UTF-8 的孤立 Unicode 代理字符。"""
    if not isinstance(value, str):
        return value
    return value.encode("utf-8", errors="ignore").decode("utf-8")


def safe_error(error: Exception, limit: int = 300) -> str:
    """返回长度受限的单行错误，且不暴露结构化载荷。"""
    message = str(error).replace("\n", " ").replace("\r", " ").strip()
    return (message or type(error).__name__)[:limit]


def result_summary(value: Dict[str, Any]) -> str:
    summary: Dict[str, Any] = {"keys": sorted(value.keys())}
    if isinstance(value.get("items"), list):
        summary["item_count"] = len(value["items"])
    if isinstance(value.get("prices"), dict):
        summary["price_count"] = len(value["prices"])
    for key in ("source", "warning", "request_id"):
        if value.get(key) is not None:
            summary[key] = value[key]
    return compact(summary)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(token in lowered for token in ("secret", "api_key", "apikey", "authorization", "sign")):
                redacted[key] = "***"
            else:
                redacted[key] = _redact(item)
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value
