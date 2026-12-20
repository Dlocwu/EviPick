from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
)

from .scope import FIELDS, price_context
from ..runtime.user_context import current_user_id, current_write_guard


class PriceMonitorStore:
    """Scoped price monitors and a transactional, durable notification inbox."""

    def __init__(self, path: str) -> None:
        self.path = Path(path).expanduser()

    def create(self, sku_id: str, title: str, target_price_cents: int,
               current_price_cents: int, material_url: Optional[str] = None,
               currency: str = "CNY", platform: str = "ebay", marketplace_id: str = "",
               price_scope: str = "listing_price_excludes_shipping_and_checkout_adjustments", user_id: str = "") -> Dict[str, Any]:
        sku_id = str(sku_id).strip()
        if not sku_id:
            raise ValueError("sku_id is required")
        _amount(target_price_cents, positive=True)
        _amount(current_price_cents)
        context = price_context({}, currency=currency, platform=platform,
                                marketplace_id=marketplace_id, price_scope=price_scope)
        if not context["currency"] or not context["platform"] or not context["price_scope"]:
            raise ValueError("monitor requires currency, platform and price_scope")
        identity = [user_id, sku_id, target_price_cents, *context.values()]
        monitor_id = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:16]
        now = _utc_now()
        with self._connect() as connection:
            old = connection.execute("SELECT * FROM price_monitors WHERE monitor_id=?", (monitor_id,)).fetchone()
            reached = current_price_cents <= target_price_cents
            status = "triggered" if reached or (old and old["status"] == "triggered") else "active"
            triggered = (old["triggered_at"] if old and old["status"] == "triggered" else now) if status == "triggered" else None
            connection.execute("""
                INSERT INTO price_monitors (monitor_id,sku_id,title,material_url,target_price_cents,
                  current_price_cents,status,created_at,updated_at,last_checked_at,triggered_at,last_error,
                  currency,platform,marketplace_id,price_scope,user_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?,?)
                ON CONFLICT(monitor_id) DO UPDATE SET title=excluded.title,material_url=excluded.material_url,
                  current_price_cents=excluded.current_price_cents,status=excluded.status,updated_at=excluded.updated_at,
                  last_checked_at=excluded.last_checked_at,triggered_at=excluded.triggered_at,last_error=NULL
            """, (monitor_id,sku_id,str(title or ""),material_url,target_price_cents,current_price_cents,status,
                  now,now,now,triggered,*context.values(),user_id))
            self._notify(connection, monitor_id)
        return self.get(monitor_id) or {}

    def list(self, status: Optional[str] = None, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        query, params = "SELECT * FROM price_monitors WHERE 1=1", []
        if status is not None:
            if status not in {"active", "triggered", "cancelled"}:
                raise ValueError("invalid monitor status")
            query += " AND status=?"
            params.append(status)
        if user_id is not None:
            query += " AND user_id=?"
            params.append(user_id)
        with self._connect() as connection:
            rows = connection.execute(query + " ORDER BY created_at DESC", params).fetchall()
        return [dict(row) for row in rows]

    def get(self, monitor_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        query, params = "SELECT * FROM price_monitors WHERE monitor_id=?", [monitor_id]
        if user_id is not None:
            query += " AND user_id=?"
            params.append(user_id)
        with self._connect() as connection:
            row = connection.execute(query, params).fetchone()
        return dict(row) if row else None

    def cancel(self, monitor_id: str, user_id: Optional[str] = None) -> bool:
        query = "UPDATE price_monitors SET status='cancelled',updated_at=? WHERE monitor_id=? AND status!='cancelled'"
        params = [_utc_now(), monitor_id]
        if user_id is not None:
            query += " AND user_id=?"
            params.append(user_id)
        with self._connect() as connection:
            return connection.execute(query, params).rowcount > 0

    def record_check(self, monitor_id: str, current_price_cents: Optional[int] = None,
                     observed_at: Optional[str] = None, error: Optional[str] = None,
                     **scope: str) -> Optional[Dict[str, Any]]:
        existing = self.get(monitor_id)
        if existing is None:
            return None
        now = observed_at or _utc_now()
        if error is None:
            _amount(current_price_cents)
            if any(existing[key] and scope.get(key) != existing[key] for key in FIELDS if key in scope):
                error = "price context changed; refusing to compare different currencies or markets"
        with self._connect() as connection:
            if error is not None:
                connection.execute("UPDATE price_monitors SET updated_at=?,last_checked_at=?,last_error=? WHERE monitor_id=? AND status='active'",
                                   (now,now,str(error)[:500],monitor_id))
            else:
                reached = current_price_cents <= existing["target_price_cents"]
                connection.execute("""UPDATE price_monitors SET current_price_cents=?,status=?,updated_at=?,
                    last_checked_at=?,triggered_at=COALESCE(triggered_at,?),last_error=NULL
                    WHERE monitor_id=? AND status='active'""",
                    (current_price_cents,"triggered" if reached else "active",now,now,now if reached else None,monitor_id))
                self._notify(connection, monitor_id)
        return self.get(monitor_id)

    def notifications(self, user_id: str = "", unread_only: bool = True) -> List[Dict[str, Any]]:
        query = "SELECT * FROM price_notifications WHERE user_id=?"
        if unread_only:
            query += " AND read_at IS NULL"
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(query + " ORDER BY created_at DESC LIMIT 100", (user_id,))]

    def acknowledge(self, notification_id: str, user_id: str = "") -> bool:
        with self._connect() as connection:
            return connection.execute("UPDATE price_notifications SET read_at=? WHERE notification_id=? AND user_id=?",
                                      (_utc_now(),notification_id,user_id)).rowcount > 0

    @staticmethod
    def _notify(connection: sqlite3.Connection, monitor_id: str) -> None:
        row = connection.execute("SELECT * FROM price_monitors WHERE monitor_id=? AND status='triggered'", (monitor_id,)).fetchone()
        if row:
            event_id = hashlib.sha256((monitor_id + ":" + row["triggered_at"]).encode()).hexdigest()[:32]
            connection.execute("""INSERT OR IGNORE INTO price_notifications
                (notification_id,monitor_id,user_id,title,currency,current_price_cents,target_price_cents,created_at)
                VALUES (?,?,?,?,?,?,?,?)""", (event_id,monitor_id,row["user_id"],row["title"],row["currency"],
                row["current_price_cents"],row["target_price_cents"],row["triggered_at"]))

    def counts(self) -> Dict[str, int]:
        with self._connect() as connection:
            rows = connection.execute("SELECT status,COUNT(*) FROM price_monitors GROUP BY status").fetchall()
        return {**{"active":0,"triggered":0,"cancelled":0}, **{str(row[0]):int(row[1]) for row in rows}}

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS price_monitors (
            monitor_id TEXT PRIMARY KEY,sku_id TEXT NOT NULL,title TEXT NOT NULL DEFAULT '',material_url TEXT,
            target_price_cents INTEGER NOT NULL,current_price_cents INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('active','triggered','cancelled')),
            created_at TEXT NOT NULL,updated_at TEXT NOT NULL,last_checked_at TEXT,triggered_at TEXT,last_error TEXT,
            currency TEXT NOT NULL DEFAULT '',platform TEXT NOT NULL DEFAULT '',marketplace_id TEXT NOT NULL DEFAULT '',
            price_scope TEXT NOT NULL DEFAULT '',user_id TEXT NOT NULL DEFAULT '')""")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(price_monitors)")}
        for column in (*FIELDS, "user_id"):
            if column not in columns:
                connection.execute("ALTER TABLE price_monitors ADD COLUMN " + column + " TEXT NOT NULL DEFAULT ''")
        # Legacy tasks have no reliable currency/market. Keep their records but
        # pause them until explicitly recreated with a known price context.
        connection.execute("UPDATE price_monitors SET status='cancelled',last_error='legacy monitor has unknown price context; recreate it' WHERE currency='' AND status='active'")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_price_monitors_status ON price_monitors (status,updated_at)")
        connection.execute("""CREATE TABLE IF NOT EXISTS price_notifications (
            notification_id TEXT PRIMARY KEY,monitor_id TEXT NOT NULL,user_id TEXT NOT NULL,
            title TEXT NOT NULL,currency TEXT NOT NULL,current_price_cents INTEGER NOT NULL,
            target_price_cents INTEGER NOT NULL,created_at TEXT NOT NULL,read_at TEXT)""")
        return connection


class PriceMonitorTools:
    def __init__(self, store: PriceMonitorStore) -> None:
        self.store = store

    async def create(self, sku_id: str, title: str, target_price_cents: int, current_price_cents: int,
                     material_url: Optional[str] = None, _idempotency_key: str = "", **scope: str) -> Dict[str, Any]:
        # Ownership is never accepted from a model-generated argument.
        scope.pop("user_id", None)
        with current_write_guard.get()():
            return self.store.create(sku_id,title,target_price_cents,current_price_cents,material_url,
                                     user_id=current_user_id.get(),**scope)


async def check_active_monitors(store: PriceMonitorStore, search: Any) -> Dict[str, Any]:
    results, errors = [], []
    triggered = 0
    owner = getattr(search, "__self__", None)
    lookup = getattr(owner, "lookup_offer", None)
    for task in store.list("active"):
        try:
            if callable(lookup):
                item = await lookup(task["sku_id"])
                payload = {"items":[item], "observed_at":item.get("observed_at")}
            else:
                payload = await search(keyword=task["sku_id"],page_size=1)
                item = next((row for row in payload.get("items", []) if row.get("sku_id") == task["sku_id"]), None)
            if item is None:
                raise RuntimeError("product source did not return the monitored listing")
            context = price_context(item, payload.get("price_source") or payload.get("source", ""),
                **{key: payload[key] for key in FIELDS if payload.get(key) and not item.get(key)})
            # Old/custom test adapters may omit context; trusted production
            # adapters must preserve every stored identity field.
            for key in FIELDS:
                if task[key] and context[key] != task[key]:
                    if key in item or payload.get("source") or callable(lookup):
                        raise ValueError("monitored price context mismatch: " + key)
            updated = store.record_check(task["monitor_id"],item.get("current_price_cents"),payload.get("observed_at"))
            if updated and updated["status"] == "triggered":
                triggered += 1
            if updated:
                results.append(updated)
        except Exception as exc:
            store.record_check(task["monitor_id"],error=str(exc))
            errors.append({"monitor_id":task["monitor_id"],"error":str(exc)[:500]})
    return {"checked":len(results)+len(errors),"triggered":triggered,"results":results,"errors":errors}


def _amount(value: Any, positive: bool = False) -> None:
    if type(value) is not int or value < (1 if positive else 0):
        raise ValueError("price must be a positive integer" if positive else "price must be a non-negative integer")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")
