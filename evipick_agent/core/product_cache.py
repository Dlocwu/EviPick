"""商品详情与 LLM 维度打分的本地缓存（SQLite，按 sku 持久化，带 TTL）。

只缓存"基本不变"的数据：商品详情（aspects/description/图片）与 LLM 三维打分；
价格、库存等实时数据不在这里缓存（必须每次向 eBay 查询或使用短 TTL 的内存缓存）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterable,
    Mapping,
    Optional,
)

DEFAULT_CACHE_DB = str(
    Path(__file__).resolve().parents[2] / ".evipick" / "product_cache.sqlite3"
)
DEFAULT_DETAILS_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_SCORES_TTL_SECONDS = 30 * 24 * 3600


class ProductCache:
    """SQLite 商品缓存：product_details（详情）+ llm_scores（LLM 维度分）。"""

    def __init__(
        self,
        db_path: str,
        details_ttl_seconds: int = DEFAULT_DETAILS_TTL_SECONDS,
        scores_ttl_seconds: int = DEFAULT_SCORES_TTL_SECONDS,
    ) -> None:
        if not db_path:
            raise ValueError("db_path is required")
        self.db_path = str(db_path)
        self.details_ttl_seconds = int(details_ttl_seconds)
        self.scores_ttl_seconds = int(scores_ttl_seconds)
        self._lock = threading.Lock()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS product_details (
                    sku_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS llm_scores (
                    sku_id TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (sku_id, prompt_version)
                )
                """
            )
            self._conn.commit()

    # ---- 商品详情 ----

    def get_details(self, sku_id: str) -> Optional[Dict[str, Any]]:
        row = self._fetch_one(
            "SELECT payload, updated_at FROM product_details WHERE sku_id = ?",
            (str(sku_id),),
        )
        if row is None:
            return None
        payload, updated_at = row
        if time.time() - float(updated_at) > self.details_ttl_seconds:
            return None
        return self._loads_dict(payload)

    def set_details(self, sku_id: str, detail: Mapping[str, Any]) -> None:
        if not isinstance(detail, Mapping):
            return
        self._write(
            "INSERT OR REPLACE INTO product_details (sku_id, payload, updated_at) VALUES (?, ?, ?)",
            (str(sku_id), json.dumps(dict(detail), ensure_ascii=False), time.time()),
        )

    # ---- LLM 打分 ----

    def get_scores(
        self, sku_ids: Iterable[str], prompt_version: str
    ) -> Dict[str, Dict[str, float]]:
        result: Dict[str, Dict[str, float]] = {}
        for sku_id in sku_ids:
            row = self._fetch_one(
                "SELECT payload, updated_at FROM llm_scores WHERE sku_id = ? AND prompt_version = ?",
                (str(sku_id), str(prompt_version)),
            )
            if row is None:
                continue
            payload, updated_at = row
            if time.time() - float(updated_at) > self.scores_ttl_seconds:
                continue
            parsed = self._loads_dict(payload)
            if isinstance(parsed, dict):
                result[str(sku_id)] = parsed
        return result

    def set_scores(
        self, scores: Mapping[str, Mapping[str, float]], prompt_version: str
    ) -> None:
        now = time.time()
        rows = [
            (
                str(sku_id),
                str(prompt_version),
                json.dumps(dict(dims), ensure_ascii=False),
                now,
            )
            for sku_id, dims in scores.items()
            if isinstance(dims, Mapping)
        ]
        if not rows:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO llm_scores (sku_id, prompt_version, payload, updated_at) VALUES (?, ?, ?, ?)",
                rows,
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- 内部 ----

    def _fetch_one(self, sql: str, params: tuple):
        try:
            with self._lock:
                return self._conn.execute(sql, params).fetchone()
        except Exception:  # noqa: BLE001 - 缓存读取失败不阻断主流程
            return None

    def _write(self, sql: str, params: tuple) -> None:
        try:
            with self._lock:
                self._conn.execute(sql, params)
                self._conn.commit()
        except Exception:  # noqa: BLE001 - 缓存写入失败不阻断主流程
            return

    @staticmethod
    def _loads_dict(payload: str) -> Optional[Dict[str, Any]]:
        try:
            value = json.loads(payload)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None


def get_default_product_cache() -> Optional[ProductCache]:
    """按环境变量构造默认缓存；EVIPICK_PRODUCT_CACHE_DB="" 时禁用缓存。"""
    raw = os.environ.get("EVIPICK_PRODUCT_CACHE_DB", DEFAULT_CACHE_DB).strip()
    if not raw:
        return None
    try:
        return ProductCache(raw)
    except Exception:  # noqa: BLE001 - 缓存初始化失败不阻断主流程
        return None
