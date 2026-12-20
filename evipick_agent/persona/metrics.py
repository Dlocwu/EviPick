"""角色化 MVP 指标埋点（SQLite）：角色选择率 / 决策完成率 / 角色复选率 / 信任评分。"""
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
    Optional,
)

DEFAULT_METRICS_DB = str(
    Path(__file__).resolve().parents[2] / ".evipick" / "persona_metrics.sqlite3"
)


class PersonaMetricsStore:
    def __init__(self, db_path: str) -> None:
        if not db_path:
            raise ValueError("db_path is required")
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS persona_events ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "event_type TEXT NOT NULL, session_id TEXT, persona_id TEXT, "
                "meta TEXT, created_at REAL NOT NULL)"
            )
            self._conn.commit()

    def record(
        self,
        event_type: str,
        session_id: Optional[str] = None,
        persona_id: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO persona_events "
                    "(event_type, session_id, persona_id, meta, created_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        str(event_type),
                        session_id,
                        persona_id,
                        json.dumps(meta or {}, ensure_ascii=False),
                        time.time(),
                    ),
                )
                self._conn.commit()
        except Exception:  # noqa: BLE001 - 埋点失败不阻断主流程
            return

    def counts(self) -> Dict[str, int]:
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT event_type, COUNT(*) FROM persona_events GROUP BY event_type"
                ).fetchall()
            return {str(row[0]): int(row[1]) for row in rows}
        except Exception:  # noqa: BLE001
            return {}

    def _distinct_sessions(self, event_type: str) -> int:
        """按会话去重统计事件数：同一会话内重复展示/切换只算一个用户。"""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT COUNT(DISTINCT COALESCE(session_id, 'row-' || id)) "
                    "FROM persona_events WHERE event_type = ?",
                    (str(event_type),),
                ).fetchone()
            return int(row[0]) if row else 0
        except Exception:  # noqa: BLE001
            return 0

    def summary(self) -> Dict[str, Any]:
        counts = self.counts()
        shown = self._distinct_sessions("persona_cards_shown")
        selected = self._distinct_sessions("persona_selected")
        completed = self._distinct_sessions("persona_recommendation_completed")
        reselected = self._distinct_sessions("persona_reselected")
        ratings = []
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT meta FROM persona_events WHERE event_type = 'persona_trust_rated'"
                ).fetchall()
            for (meta,) in rows:
                try:
                    ratings.append(float(json.loads(meta or "{}").get("score")))
                except (TypeError, ValueError):
                    continue
        except Exception:  # noqa: BLE001
            ratings = []
        return {
            "counts": counts,
            "selection_rate": round(selected / shown, 4) if shown else None,
            "decision_completion_rate": round(completed / selected, 4) if selected else None,
            "persona_reselect_rate": round(reselected / selected, 4) if selected else None,
            "trust_rating_avg": round(sum(ratings) / len(ratings), 2) if ratings else None,
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def get_default_metrics_store() -> Optional[PersonaMetricsStore]:
    """EVIPICK_METRICS_DB="" 时禁用埋点。"""
    raw = os.environ.get("EVIPICK_METRICS_DB", DEFAULT_METRICS_DB).strip()
    if not raw:
        return None
    try:
        return PersonaMetricsStore(raw)
    except Exception:  # noqa: BLE001
        return None
