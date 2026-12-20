from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Sequence,
)
from urllib.parse import (
    parse_qs,
    unquote,
    urlparse,
)

from ..runtime.memory import MemoryRecord


def mysql_config_from_url(url: str) -> Dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme not in {"mysql", "mysql+pymysql"}:
        raise ValueError("EVIPICK_MYSQL_URL must use mysql://")
    if not parsed.hostname or not parsed.path.strip("/"):
        raise ValueError("MySQL URL requires host and database")
    query = parse_qs(parsed.query)
    return {
        "host": parsed.hostname,
        "port": parsed.port or 3306,
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "database": unquote(parsed.path.strip("/")),
        "charset": query.get("charset", ["utf8mb4"])[0],
        "autocommit": False,
    }


class _MySQLRepository:
    def __init__(self, url: str, connect: Any = None) -> None:
        self.config = mysql_config_from_url(url)
        self._connect_override = connect

    def _connect(self):
        if self._connect_override is not None:
            return self._connect_override(**self.config)
        try:
            import pymysql
        except ImportError as exc:  # 依赖可选运行时包；pragma: no cover
            raise RuntimeError(
                "MySQL persistence requires PyMySQL; run python3 -m pip install -e ."
            ) from exc
        return pymysql.connect(
            cursorclass=pymysql.cursors.DictCursor,
            **self.config,
        )

    def _initialize_schema(self) -> None:
        connection = self._connect()
        try:
            _apply_migrations(connection)
        finally:
            connection.close()


class MySQLIdentityRepository(_MySQLRepository):
    def initialize(self) -> None:
        self._initialize_schema()

    def resolve_or_create(self, provider: str, external_subject: str) -> str:
        clean_provider = provider.strip().lower()
        clean_subject = external_subject.strip()
        if not clean_provider or not clean_subject:
            raise ValueError("provider and external_subject are required")
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT user_id FROM user_identities "
                    "WHERE provider=%s AND external_subject=%s FOR UPDATE",
                    (clean_provider, clean_subject),
                )
                row = cursor.fetchone()
                if row:
                    connection.commit()
                    return str(row["user_id"])
                user_id = str(uuid.uuid4())
                cursor.execute(
                    "INSERT INTO users (user_id,status,created_at,updated_at) "
                    "VALUES (%s,'active',NOW(),NOW())",
                    (user_id,),
                )
                cursor.execute(
                    "INSERT INTO user_identities "
                    "(user_id,provider,external_subject,created_at) VALUES (%s,%s,%s,NOW())",
                    (user_id, clean_provider, clean_subject),
                )
            connection.commit()
            return user_id
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


class MySQLSessionRepository(_MySQLRepository):
    def initialize(self) -> None:
        self._initialize_schema()

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT session_id,user_id,phase,context_json,created_at,updated_at,expires_at "
                    "FROM conversation_sessions WHERE session_id=%s",
                    (session_id,),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                cursor.execute(
                    "SELECT turn_id,user_text,assistant_text,intent,created_at "
                    "FROM conversation_turns WHERE session_id=%s ORDER BY turn_id ASC",
                    (session_id,),
                )
                turns = cursor.fetchall() or []
            context = _json_value(row.get("context_json"))
            return {
                "session_id": str(row["session_id"]),
                "user_id": row.get("user_id"),
                "phase": str(row.get("phase") or "idle"),
                "context": context if isinstance(context, dict) else {},
                "created_at": _iso(row.get("created_at")),
                "updated_at": _iso(row.get("updated_at")),
                "expires_at": _iso(row.get("expires_at")) if row.get("expires_at") else None,
                "turns": [
                    {
                        "turn_id": int(turn["turn_id"]),
                        "user": str(turn.get("user_text") or ""),
                        "assistant": str(turn.get("assistant_text") or ""),
                        "intent": str(turn.get("intent") or "open_ended"),
                        "created_at": _iso(turn.get("created_at")),
                    }
                    for turn in turns
                ],
            }
        finally:
            connection.close()

    def save(self, record: Dict[str, Any]) -> None:
        connection = self._connect()
        try:
            context = record.get("context", {})
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO conversation_sessions "
                    "(session_id,user_id,phase,context_json,created_at,updated_at,expires_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE user_id=VALUES(user_id),phase=VALUES(phase),"
                    "context_json=VALUES(context_json),updated_at=VALUES(updated_at),"
                    "expires_at=VALUES(expires_at)",
                    (
                        record["session_id"],
                        record.get("user_id"),
                        record.get("phase", "idle"),
                        json.dumps(context, ensure_ascii=False),
                        record["created_at"],
                        record["updated_at"],
                        record.get("expires_at"),
                    ),
                )
                for turn in record.get("turns", []):
                    cursor.execute(
                        "INSERT INTO conversation_turns "
                        "(session_id,turn_id,user_id,user_text,assistant_text,intent,created_at) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s) "
                        "ON DUPLICATE KEY UPDATE user_text=VALUES(user_text),"
                        "assistant_text=VALUES(assistant_text),intent=VALUES(intent)",
                        (
                            record["session_id"],
                            turn["turn_id"],
                            record.get("user_id"),
                            turn["user"],
                            turn["assistant"],
                            turn["intent"],
                            turn["created_at"],
                        ),
                    )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def delete(self, session_id: str) -> bool:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM conversation_sessions WHERE session_id=%s",
                    (session_id,),
                )
                deleted = cursor.rowcount > 0
            connection.commit()
            return deleted
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


class MySQLMemoryRepository(_MySQLRepository):
    def initialize(self) -> None:
        self._initialize_schema()

    def upsert(self, memory: MemoryRecord) -> None:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO user_memories "
                    "(memory_id,user_id,memory_type,category,attribute_name,content,"
                    "structured_value_json,polarity,confidence,source_session_id,source_turn_id,status,"
                    "created_at,updated_at,expires_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE memory_type=VALUES(memory_type),"
                    "category=VALUES(category),attribute_name=VALUES(attribute_name),"
                    "content=VALUES(content),structured_value_json=VALUES(structured_value_json),"
                    "polarity=VALUES(polarity),confidence=VALUES(confidence),"
                    "source_session_id=VALUES(source_session_id),"
                    "source_turn_id=VALUES(source_turn_id),status=VALUES(status),"
                    "updated_at=VALUES(updated_at),expires_at=VALUES(expires_at)",
                    _memory_values(memory),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def get_many(self, user_id: str, memory_ids: Sequence[str]) -> List[MemoryRecord]:
        clean_ids = list(dict.fromkeys(str(value) for value in memory_ids if value))[:100]
        if not clean_ids:
            return []
        placeholders = ",".join(["%s"] * len(clean_ids))
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                sql = (
                    "SELECT * FROM user_memories WHERE user_id=%s AND memory_id IN ("
                    + placeholders
                    + ")"
                )
                cursor.execute(sql, tuple([user_id] + clean_ids))
                rows = cursor.fetchall() or []
            return [_memory_from_row(row) for row in rows]
        finally:
            connection.close()

    def set_status(self, user_id: str, memory_id: str, status: str) -> bool:
        if status not in {"active", "superseded", "deleted"}:
            raise ValueError("invalid memory status")
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE user_memories SET status=%s,updated_at=NOW() "
                    "WHERE user_id=%s AND memory_id=%s",
                    (status, user_id, memory_id),
                )
                changed = cursor.rowcount > 0
            connection.commit()
            return changed
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def list_relevant(
        self,
        user_id: str,
        category: Optional[str] = None,
        limit: int = 20,
    ) -> List[MemoryRecord]:
        connection = self._connect()
        try:
            sql = (
                "SELECT * FROM user_memories WHERE user_id=%s AND status='active' "
                "AND (expires_at IS NULL OR expires_at > NOW())"
            )
            args: List[Any] = [user_id]
            if category:
                sql += " AND (category=%s OR category IS NULL)"
                args.append(category)
            sql += " ORDER BY confidence DESC,updated_at DESC LIMIT %s"
            args.append(max(1, min(int(limit), 100)))
            with connection.cursor() as cursor:
                cursor.execute(sql, tuple(args))
                rows = cursor.fetchall() or []
            return [_memory_from_row(row) for row in rows]
        finally:
            connection.close()


def _memory_values(memory: MemoryRecord) -> tuple:
    return (
        memory.memory_id,
        memory.user_id,
        memory.memory_type,
        memory.category,
        memory.attribute_name,
        memory.content,
        json.dumps(memory.structured_value, ensure_ascii=False),
        memory.polarity,
        float(memory.confidence),
        memory.source_session_id,
        memory.source_turn_id,
        memory.status,
        memory.created_at,
        memory.updated_at,
        memory.expires_at,
    )


def _memory_from_row(row: Dict[str, Any]) -> MemoryRecord:
    structured = _json_value(row.get("structured_value_json"))
    return MemoryRecord(
        memory_id=str(row["memory_id"]),
        user_id=str(row["user_id"]),
        memory_type=str(row["memory_type"]),
        category=row.get("category"),
        attribute_name=row.get("attribute_name"),
        content=str(row.get("content") or ""),
        structured_value=structured if isinstance(structured, dict) else {},
        polarity=row.get("polarity"),
        confidence=float(row.get("confidence") or 0),
        source_session_id=row.get("source_session_id"),
        source_turn_id=row.get("source_turn_id"),
        status=str(row.get("status") or "active"),
        created_at=_iso(row.get("created_at")),
        updated_at=_iso(row.get("updated_at")),
        expires_at=_iso(row.get("expires_at")) if row.get("expires_at") else None,
    )


def _json_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str) and value:
        return json.loads(value)
    return {}


def _iso(value: Any) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat(timespec="seconds")
    return str(value or "")


def initialize_mysql_schema(url: str, connect: Any = None) -> None:
    """将所有尚未执行的编号迁移应用到已配置的数据库。"""
    _MySQLRepository(url, connect=connect)._initialize_schema()


def _apply_migrations(connection: Any) -> None:
    migrations = _migration_files()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version VARCHAR(255) PRIMARY KEY,"
                "applied_at DATETIME NOT NULL"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute("SELECT version FROM schema_migrations")
            applied = {
                str(row["version"] if isinstance(row, dict) else row[0])
                for row in (cursor.fetchall() or [])
            }
            for path in migrations:
                version = path.stem
                if version in applied:
                    continue
                for statement in _split_sql_statements(path.read_text(encoding="utf-8")):
                    cursor.execute(statement)
                cursor.execute(
                    "INSERT INTO schema_migrations (version,applied_at) VALUES (%s,NOW())",
                    (version,),
                )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _migration_files() -> List[Path]:
    configured = os.environ.get("EVIPICK_MYSQL_MIGRATIONS_DIR", "").strip()
    directory = (
        Path(configured).expanduser()
        if configured
        else Path(__file__).resolve().parents[2] / "migrations" / "mysql"
    )
    files = sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise RuntimeError("no MySQL migrations found in %s" % directory)
    return files


def _split_sql_statements(source: str) -> List[str]:
    """将项目中的简单 DDL 迁移拆分成可执行语句。"""
    return [statement.strip() for statement in source.split(";") if statement.strip()]
