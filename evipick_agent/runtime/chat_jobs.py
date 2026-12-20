"""Durable acceptance and bounded background execution for HTTP chat requests."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    Dict,
    Optional,
)

from ..core.conversation import (
    ConversationManager,
    SessionNotFoundError,
    SessionAccessDeniedError,
)

from .progress import progress_callback


def chat_payload(result: Any) -> Dict[str, Any]:
    response = result.response
    return {"session_id":result.session_id,"turn_id":result.turn_id,"intent":response.intent.value,
            "answer":response.answer,"verified":response.verified,"issues":[vars(issue) for issue in response.issues],
            "trace":response.trace}


class JobConflictError(ValueError):
    pass


class JobCapacityError(RuntimeError):
    pass


class ChatJobs:
    def __init__(self, manager: ConversationManager, path: str, timeout_seconds: float = 110,
                 workers: int = 4, capacity: int = 100) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0 or capacity < 1:
            raise ValueError("job timeout and capacity must be positive")
        self.manager, self.path, self.timeout_seconds, self.capacity = manager, Path(path), timeout_seconds, capacity
        self._lock = threading.Lock()
        self._closed = False
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="evipick-chat")
        with self._connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS chat_jobs (
                job_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,fingerprint TEXT NOT NULL,
                session_id TEXT NOT NULL,status TEXT NOT NULL,stage TEXT NOT NULL,message TEXT,
                result_json TEXT,error_code TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
                UNIQUE(user_id,request_id))""")
            # Never replay an ambiguous write after restart.
            connection.execute("UPDATE chat_jobs SET status='failed',stage='failed',error_code='JOB_INTERRUPTED',message=NULL WHERE status IN ('queued','running')")

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def submit(self, message: str, session_id: Optional[str], request_id: str, user_id: Optional[str] = None) -> Dict[str, Any]:
        if not isinstance(message, str) or not message.strip() or len(message) > 10000:
            raise ValueError("message must contain 1-10000 characters")
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", request_id):
            raise ValueError("request_id must contain 16-80 letters, digits, underscores or hyphens")
        owner = user_id or ""
        fingerprint = hashlib.sha256(json.dumps([message,session_id],ensure_ascii=False).encode()).hexdigest()
        with self._lock:
            if self._closed:
                raise JobCapacityError("server is stopping")
            with self._connect() as connection:
                row = connection.execute("SELECT * FROM chat_jobs WHERE user_id=? AND request_id=?", (owner,request_id)).fetchone()
                if row:
                    if row["fingerprint"] != fingerprint:
                        raise JobConflictError("request_id was already used for different input")
                    # Deletion/expiry also revokes access to retained job results.
                    self.manager.get_session(row["session_id"], user_id)
                    return self._view(row)
                count = connection.execute("SELECT COUNT(*) FROM chat_jobs WHERE status IN ('queued','running')").fetchone()[0]
                if count >= self.capacity:
                    raise JobCapacityError("too many pending jobs")
                if session_id:
                    self.manager.get_session(session_id,user_id)
                    busy = connection.execute("SELECT 1 FROM chat_jobs WHERE session_id=? AND status IN ('queued','running')", (session_id,)).fetchone()
                    if busy:
                        raise JobConflictError("session already has a pending job")
                else:
                    session_id = self.manager.create_session(user_id).session_id
                job_id, now = uuid.uuid4().hex, _now()
                connection.execute("INSERT INTO chat_jobs VALUES (?,?,?,?,?,'queued','queued',?,NULL,NULL,?,?)",
                                   (job_id,owner,request_id,fingerprint,session_id,message,now,now))
            self._pool.submit(self._run, job_id, message, session_id, user_id)
            return self.get(job_id,user_id)

    def get(self, job_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM chat_jobs WHERE job_id=? AND user_id=?", (job_id,user_id or "")).fetchone()
        if row is None:
            return None
        self.manager.get_session(row["session_id"], user_id)
        if row["status"] == "queued" and (datetime.now(timezone.utc) - datetime.fromisoformat(row["created_at"])).total_seconds() >= self.timeout_seconds:
            with self._connect() as connection:
                connection.execute("UPDATE chat_jobs SET status='failed',stage='failed',error_code='JOB_TIMEOUT',message=NULL WHERE job_id=? AND status='queued'", (job_id,))
            return self.get(job_id,user_id)
        return self._view(row)

    @staticmethod
    def _view(row: sqlite3.Row) -> Dict[str, Any]:
        return {"job_id":row["job_id"],"session_id":row["session_id"],"status":row["status"],
                "stage":row["stage"],"result":json.loads(row["result_json"]) if row["result_json"] else None,
                "error":{"code":row["error_code"]} if row["error_code"] else None}

    def _stage(self, job_id: str, stage: str) -> None:
        with self._connect() as connection:
            connection.execute("UPDATE chat_jobs SET stage=?,updated_at=? WHERE job_id=? AND status='running'", (stage,_now(),job_id))

    def _run(self, job_id: str, message: str, session_id: str, user_id: Optional[str]) -> None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM chat_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None or row["status"] != "queued":
                return
            remaining = self.timeout_seconds - (datetime.now(timezone.utc) - datetime.fromisoformat(row["created_at"])).total_seconds()
            if remaining <= 0:
                connection.execute("UPDATE chat_jobs SET status='failed',stage='failed',error_code='JOB_TIMEOUT',message=NULL WHERE job_id=?", (job_id,))
                return
            connection.execute("UPDATE chat_jobs SET status='running',stage='understanding',updated_at=? WHERE job_id=?", (_now(),job_id))
        async def execute() -> Any:
            token = progress_callback.set(lambda stage: self._stage(job_id,stage))
            try:
                return await asyncio.wait_for(self.manager.chat(message,session_id,user_id),remaining)
            except asyncio.TimeoutError:
                # asyncio.run waits for outstanding to_thread network I/O during
                # shutdown; publish the deadline before that cleanup completes.
                with self._connect() as connection:
                    connection.execute("UPDATE chat_jobs SET status='failed',stage='failed',message=NULL,error_code='JOB_TIMEOUT',updated_at=? WHERE job_id=?", (_now(),job_id))
                raise
            finally:
                progress_callback.reset(token)
        try:
            result = asyncio.run(execute())
            # A deletion after completion must not leave a readable job payload.
            with self._lock:
                self.manager.get_session(session_id,user_id)
                with self._connect() as connection:
                    connection.execute("UPDATE chat_jobs SET status='complete',stage='complete',result_json=?,message=NULL,updated_at=? WHERE job_id=?",
                                       (json.dumps(chat_payload(result),ensure_ascii=False),_now(),job_id))
        except Exception as exc:
            code = "JOB_TIMEOUT" if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) else (
                "SESSION_NOT_FOUND" if isinstance(exc,(SessionNotFoundError,SessionAccessDeniedError)) else "JOB_FAILED")
            with self._connect() as connection:
                connection.execute("UPDATE chat_jobs SET status='failed',stage='failed',message=NULL,error_code=?,updated_at=? WHERE job_id=?", (code,_now(),job_id))

    def delete_session(self, session_id: str) -> None:
        with self._lock:
            with self._connect() as connection:
                # Retain the request-key tombstone so retries cannot recreate
                # a deliberately deleted research session.
                connection.execute("UPDATE chat_jobs SET message=NULL,result_json=NULL,error_code='SESSION_NOT_FOUND' WHERE session_id=?", (session_id,))

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=True)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
