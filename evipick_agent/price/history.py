from __future__ import annotations

import re
import sqlite3
from datetime import (
    datetime,
    timedelta,
    timezone,
)
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
)
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .scope import FIELDS, price_context


MIN_LOWEST_PRICE_DAYS = 2
MIN_ANALYSIS_DAYS = 30
MIN_COVERAGE_RATIO = 0.5


class PriceHistoryStore:
    """支持按日聚合和来源追踪的本地价格快照。"""

    def __init__(self, path: str, timezone_name: str = "Asia/Shanghai") -> None:
        self.path = Path(path).expanduser()
        try:
            self.timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("unknown price history timezone: %s" % timezone_name) from exc

    def record_items(
        self,
        items: Iterable[Mapping[str, Any]],
        observed_at: Optional[str],
        source: str = "ebay_browse_api",
        **scope: str,
    ) -> None:
        timestamp = _normalize_timestamp(observed_at, self.timezone)
        rows = []
        for item in items:
            sku_id = str(item.get("sku_id") or "").strip()
            price = item.get("current_price_cents")
            if sku_id and isinstance(price, int) and price >= 0:
                rows.append(
                    (sku_id, timestamp, price, str(item.get("title") or ""), _source(source),
                     *price_context(item, source, **scope).values())
                )
        self._record_rows(rows)

    def record_history_points(
        self,
        sku_id: str,
        points: Iterable[Mapping[str, Any]],
        source: str,
        title: str = "",
        **scope: str,
    ) -> int:
        """从已授权的外部历史数据源导入标准化价格点。"""
        clean_sku = str(sku_id).strip()
        if not clean_sku:
            raise ValueError("sku_id is required")
        clean_source = _source(source)
        rows = []
        for point in points:
            price = point.get("price_cents")
            if not isinstance(price, int) or price < 0:
                raise ValueError("each history point requires non-negative price_cents")
            observed = point.get("observed_at") or point.get("date")
            rows.append(
                (
                    clean_sku,
                    _normalize_timestamp(observed, self.timezone),
                    price,
                    str(point.get("title") or title),
                    clean_source,
                    *price_context(point, clean_source, **scope).values(),
                )
            )
        self._record_rows(rows)
        return len(rows)

    def summaries(
        self,
        current_prices: Mapping[str, int],
        history_days: int = 180,
        source: Optional[str] = None,
        **scope: str,
    ) -> Dict[str, Dict[str, Any]]:
        if not current_prices:
            return {}
        rows = self._load_rows(list(current_prices), history_days, source=source, **scope)
        grouped: Dict[str, list] = {str(sku): [] for sku in current_prices}
        for row in rows:
            grouped.setdefault(str(row["sku_id"]), []).append(row)
        result: Dict[str, Dict[str, Any]] = {}
        for sku_id, samples in grouped.items():
            identities = {tuple(row[key] for key in FIELDS) for row in samples}
            points = self._daily_points(samples) if len(identities) <= 1 else []
            result[sku_id] = _summary(points, len(samples) if points else 0, current_prices[sku_id])
            if len(identities) > 1:
                result[sku_id].update(history_quality="ambiguous_scope", warning="select a currency and price scope")
        return result

    def history(self, sku_id: str, history_days: int = 180, **scope: str) -> Dict[str, Any]:
        clean_sku = str(sku_id).strip()
        if not clean_sku:
            raise ValueError("sku_id is required")
        if not 1 <= int(history_days) <= 3650:
            raise ValueError("history_days must be between 1 and 3650")
        rows = self._load_rows([clean_sku], int(history_days), **scope)
        identities = {tuple(row[key] for key in FIELDS) for row in rows}
        if len(identities) > 1:
            raise ValueError("multiple price contexts: specify currency, platform, marketplace_id and price_scope")
        context = dict(zip(FIELDS, next(iter(identities)))) if identities else price_context({}, **scope)
        points = self._daily_points(rows)
        current = points[-1]["last_price_cents"] if points else None
        summary = (
            _summary(points, len(rows), current)
            if isinstance(current, int)
            else _summary([], 0, 0)
        )
        title = next((str(row["title"]) for row in reversed(rows) if row["title"]), "")
        return {
            "sku_id": clean_sku,
            **context,
            "title": title,
            "history_days_requested": int(history_days),
            "summary": summary,
            "points": points,
        }

    def _daily_points(self, rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        buckets: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            observed = _parse_timestamp(str(row["observed_at"]), self.timezone)
            day = observed.astimezone(self.timezone).date().isoformat()
            price = int(row["price_cents"])
            bucket = buckets.setdefault(
                day,
                {
                    "date": day,
                    "min_price_cents": price,
                    "max_price_cents": price,
                    "last_price_cents": price,
                    "sample_count": 0,
                    "sources": set(),
                    "_last_at": observed,
                },
            )
            bucket["min_price_cents"] = min(bucket["min_price_cents"], price)
            bucket["max_price_cents"] = max(bucket["max_price_cents"], price)
            bucket["sample_count"] += 1
            bucket["sources"].add(str(row["source"] or "unknown"))
            if observed >= bucket["_last_at"]:
                bucket["last_price_cents"] = price
                bucket["_last_at"] = observed
        points = []
        for day in sorted(buckets):
            point = buckets[day]
            point.pop("_last_at", None)
            point["sources"] = sorted(point["sources"])
            points.append(point)
        return points

    def _load_rows(
        self,
        sku_ids: List[str],
        history_days: int,
        source: Optional[str] = None,
        **scope: str,
    ) -> List[sqlite3.Row]:
        if not sku_ids:
            return []
        cutoff_date = (
            datetime.now(self.timezone).date() - timedelta(days=history_days - 1)
        ).isoformat()
        placeholders = ",".join("?" for _ in sku_ids)
        query = (
            "SELECT * FROM price_snapshots "
            "WHERE substr(observed_at, 1, 10) >= ? AND sku_id IN (%s) "
            % placeholders
        )
        params: List[Any] = [cutoff_date, *sku_ids]
        if source:
            query += "AND source = ? "
            params.append(_source(source))
        if set(scope) - set(FIELDS):
            raise ValueError("unknown price context")
        for key, value in scope.items():
            query += "AND " + key + " = ? "
            params.append(value)
        query += "ORDER BY observed_at"
        with self._connect() as connection:
            return connection.execute(query, params).fetchall()

    def _record_rows(self, rows: Sequence[tuple]) -> None:
        if not rows:
            return
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT OR REPLACE INTO price_snapshots
                    (sku_id, observed_at, price_cents, title, source, currency, platform, marketplace_id, price_scope)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(price_snapshots)")}
        legacy = bool(columns and "currency" not in columns)
        if legacy:
            connection.execute("ALTER TABLE price_snapshots RENAME TO price_snapshots_legacy")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS price_snapshots (
                sku_id TEXT NOT NULL, observed_at TEXT NOT NULL, price_cents INTEGER NOT NULL,
                title TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'ebay_browse_api',
                currency TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '',
                marketplace_id TEXT NOT NULL DEFAULT '', price_scope TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (sku_id, observed_at, currency, platform, marketplace_id, price_scope)
            )
        """)
        if legacy:
            # Unknown legacy currencies stay unknown; never assume an eBay market.
            rows = connection.execute("SELECT * FROM price_snapshots_legacy").fetchall()
            for row in rows:
                source = row["source"] if "source" in columns else "ebay_browse_api"
                context = price_context({}, source)
                connection.execute("INSERT OR IGNORE INTO price_snapshots VALUES (?,?,?,?,?,?,?,?,?)",
                    (row["sku_id"], row["observed_at"], row["price_cents"], row["title"], source, *context.values()))
            connection.execute("DROP TABLE price_snapshots_legacy")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_price_snapshots_lookup ON price_snapshots (sku_id, observed_at)")
        return connection


def _summary(
    points: Sequence[Mapping[str, Any]],
    raw_sample_count: int,
    current_price_cents: int,
) -> Dict[str, Any]:
    distinct_days = len(points)
    coverage_days = 0
    if points:
        first = datetime.fromisoformat(str(points[0]["date"])).date()
        last = datetime.fromisoformat(str(points[-1]["date"])).date()
        coverage_days = (last - first).days + 1
    coverage_ratio = distinct_days / coverage_days if coverage_days else 0.0
    quality = _quality(distinct_days, coverage_ratio)
    trusted_low = distinct_days >= MIN_LOWEST_PRICE_DAYS
    lowest = (
        min(int(point["min_price_cents"]) for point in points)
        if trusted_low
        else None
    )
    lowest_date = None
    if lowest is not None:
        lowest_date = next(
            str(point["date"])
            for point in points
            if int(point["min_price_cents"]) == lowest
        )
    analysis_ready = distinct_days >= MIN_ANALYSIS_DAYS
    percentile = None
    if analysis_ready:
        daily_prices = [int(point["last_price_cents"]) for point in points]
        percentile = sum(price <= current_price_cents for price in daily_prices) / len(daily_prices)
    sources = sorted(
        {
            str(source)
            for point in points
            for source in point.get("sources", [])
        }
    )
    return {
        "lowest_price_cents": lowest,
        "lowest_price_date": lowest_date,
        "price_percentile": percentile,
        "is_near_lowest": bool(
            lowest is not None and current_price_cents <= round(lowest * 1.02)
        ),
        "history_days": coverage_days if trusted_low else None,
        "history_sample_count": raw_sample_count,
        "history_distinct_days": distinct_days,
        "history_daily_count": distinct_days,
        "history_coverage_ratio": round(coverage_ratio, 4),
        "history_quality": quality,
        "analysis_ready": analysis_ready,
        "timing_ready": quality in {"sufficient", "strong"},
        "history_sources": sources,
    }


def _quality(distinct_days: int, coverage_ratio: float) -> str:
    if distinct_days == 0:
        return "no_data"
    if distinct_days < 7:
        return "collecting"
    if distinct_days < MIN_ANALYSIS_DAYS:
        return "insufficient"
    if coverage_ratio < MIN_COVERAGE_RATIO:
        return "sparse"
    if distinct_days < 90:
        return "sufficient"
    return "strong"


def _source(value: str) -> str:
    clean = str(value or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,40}", clean):
        raise ValueError(
            "source must use 1-40 lowercase letters, digits, underscores or hyphens"
        )
    return clean


def _normalize_timestamp(value: Any, local_timezone: ZoneInfo) -> str:
    if value is None or value == "":
        return datetime.now(timezone.utc).isoformat()
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return (
            datetime.fromisoformat(text + "T12:00:00")
            .replace(tzinfo=local_timezone)
            .isoformat()
        )
    return _parse_timestamp(text, local_timezone).isoformat()


def _parse_timestamp(value: str, local_timezone: ZoneInfo) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid history timestamp: %s" % value) from exc
    return parsed.replace(tzinfo=local_timezone) if parsed.tzinfo is None else parsed
