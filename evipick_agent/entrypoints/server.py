from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import math
import tempfile
import threading
import uuid
from dataclasses import asdict
from pathlib import Path
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import (
    Any,
    Dict,
    Optional,
)
from urllib.parse import (
    parse_qs,
    unquote,
    urlparse,
)

from ..core.agent import build_runtime_agent
from ..core.conversation import (
    ConversationManager,
    SessionNotFoundError,
    SessionAccessDeniedError,
)
from ..runtime.chat_jobs import (
    ChatJobs,
    JobConflictError,
    JobCapacityError,
    chat_payload,
)
from ..price.monitor import check_active_monitors
from ..core.commerce import COMMERCE_SEARCH
from ..price.scope import FIELDS
from ..runtime.dotenv_loader import load_dotenv
from ..runtime.logging_setup import configure_logging, logger
from ..storage.mysql import MySQLSessionRepository, MySQLIdentityRepository


class EviPickHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple,
        manager: ConversationManager,
        cors_origin: str,
        api_key: str = "",
        user_tokens: Optional[Dict[str, str]] = None,
        jobs_path: Optional[str] = None,
        request_timeout: float = 110.0,
        monitor_interval_seconds: float = 0,
    ) -> None:
        super().__init__(server_address, EviPickRequestHandler)
        self.manager = manager
        self.cors_origin = cors_origin
        self.api_key = api_key
        self.user_tokens = user_tokens or {}
        if not math.isfinite(request_timeout) or request_timeout <= 0:
            raise ValueError("request timeout must be a positive finite number")
        for token, user_id in self.user_tokens.items():
            if len(token) < 32:
                raise ValueError("user tokens must contain at least 32 characters")
            uuid.UUID(user_id)
        self.request_timeout = request_timeout
        self._job_temp = tempfile.TemporaryDirectory(prefix="evipick-jobs-") if not jobs_path else None
        self.jobs = ChatJobs(manager, jobs_path or str(Path(self._job_temp.name) / "jobs.sqlite3"), request_timeout)
        self._monitor_stop = threading.Event()
        self._monitor_thread = None
        if monitor_interval_seconds:
            if not math.isfinite(monitor_interval_seconds) or monitor_interval_seconds < 1:
                raise ValueError("monitor interval must be >= 1 second, or zero to disable")
            self._monitor_thread = threading.Thread(target=self._watch_monitors, args=(monitor_interval_seconds,), daemon=True)
            self._monitor_thread.start()

    def _watch_monitors(self, interval: float) -> None:
        store = self.manager.agent.monitor_store
        tool = self.manager.agent.registry.get(COMMERCE_SEARCH)
        if store is None or tool is None:
            return
        while not self._monitor_stop.is_set():
            try:
                asyncio.run(asyncio.wait_for(check_active_monitors(store,tool.handler), self.request_timeout))
            except Exception as exc:
                logger("monitor").warning("scheduled_check.failed error_type=%s",type(exc).__name__)
            self._monitor_stop.wait(interval)

    def server_close(self) -> None:
        self._monitor_stop.set()
        if self._monitor_thread is not None:
            self._monitor_thread.join(timeout=1)
        self.jobs.close()
        if self._job_temp is not None:
            self._job_temp.cleanup()
        super().server_close()


class EviPickRequestHandler(BaseHTTPRequestHandler):
    server: EviPickHTTPServer

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, X-EviPick-API-Key, X-EviPick-User-Token",
        )
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok", "service": "evipick-agent"})
            return
        if path == "/ready":
            try:
                payload = self.server.manager.agent.readiness()
            except Exception:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "READINESS_FAILED", "could not check service readiness")
                return
            status = HTTPStatus.OK if payload.get("status") == "ready" else HTTPStatus.SERVICE_UNAVAILABLE
            self._json(status, payload)
            return
        if not self._authorize_api_request():
            return
        if path == "/v1/me":
            self._json(HTTPStatus.OK,{"user_id":self.user_id,"authenticated":self.user_id is not None})
            return
        if path.startswith("/v1/jobs/"):
            try:
                job = self.server.jobs.get(path.rsplit("/",1)[-1], self.user_id)
                if job is None:
                    self._error(HTTPStatus.NOT_FOUND,"JOB_NOT_FOUND","job does not exist")
                else:
                    self._json(HTTPStatus.OK,job)
            except (SessionNotFoundError, SessionAccessDeniedError):
                self._error(HTTPStatus.NOT_FOUND,"SESSION_NOT_FOUND","session does not exist")
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR,"JOB_READ_FAILED","could not read job")
            return
        if path == "/v1/memories":
            if not self.user_id:
                self._error(HTTPStatus.UNAUTHORIZED,"USER_AUTH_REQUIRED","user authentication is required")
                return
            repository = self.server.manager.agent.memory_repository
            if repository is None:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE,"MEMORY_UNAVAILABLE","memory storage is disabled")
                return
            try:
                self._json(HTTPStatus.OK,{"memories":[asdict(row) for row in repository.list_relevant(self.user_id,limit=100)]})
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR,"MEMORY_READ_FAILED","could not read memories")
            return
        if path == "/v1/notifications":
            store = self.server.manager.agent.monitor_store
            if store is None:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE,"MONITOR_UNAVAILABLE","price monitor storage is disabled")
                return
            try:
                self._json(HTTPStatus.OK,{"notifications":store.notifications(self.user_id or "")})
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR,"MONITOR_READ_FAILED","could not read notifications")
            return
        if path == "/v1/monitors":
            store = self.server.manager.agent.monitor_store
            if store is None:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "MONITOR_UNAVAILABLE", "price monitor storage is disabled")
                return
            try:
                self._json(HTTPStatus.OK, {"monitors": store.list(user_id=self.user_id or "")})
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "MONITOR_READ_FAILED", "could not read price monitors")
            return
        history_sku = _history_sku_from_path(path)
        if history_sku:
            store = self.server.manager.agent.price_history_store
            if store is None:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "HISTORY_UNAVAILABLE", "price history storage is disabled")
                return
            try:
                values = parse_qs(parsed.query).get("days", ["180"])
                days = int(values[0])
                scope = {key: parse_qs(parsed.query, keep_blank_values=True)[key][0] for key in FIELDS if key in parse_qs(parsed.query, keep_blank_values=True)}
                self._json(HTTPStatus.OK, store.history(history_sku, days, **scope))
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, "INVALID_HISTORY_QUERY", str(exc))
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "HISTORY_READ_FAILED", "could not read price history")
            return
        monitor_id = _monitor_id_from_path(path)
        if monitor_id:
            store = self.server.manager.agent.monitor_store
            if store is None:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "MONITOR_UNAVAILABLE", "price monitor storage is disabled")
                return
            try:
                monitor = store.get(monitor_id,user_id=self.user_id or "")
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "MONITOR_READ_FAILED", "could not read price monitor")
                return
            if monitor is None:
                self._error(HTTPStatus.NOT_FOUND, "MONITOR_NOT_FOUND", "price monitor does not exist")
            else:
                self._json(HTTPStatus.OK, monitor)
            return
        session_id = _session_id_from_path(path)
        if session_id:
            try:
                self._json(HTTPStatus.OK, self.server.manager.session_summary(session_id,self.user_id))
            except (SessionNotFoundError,SessionAccessDeniedError):
                self._error(HTTPStatus.NOT_FOUND, "SESSION_NOT_FOUND", "session does not exist")
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "SESSION_READ_FAILED", "could not read session")
            return
        self._error(HTTPStatus.NOT_FOUND, "NOT_FOUND", "route does not exist")

    def do_POST(self) -> None:
        if not self._authorize_api_request():
            return
        path = urlparse(self.path).path
        if path.startswith("/v1/notifications/") and path.endswith("/read"):
            store = self.server.manager.agent.monitor_store
            try:
                acknowledged = bool(store and store.acknowledge(path.split("/")[3],self.user_id or ""))
                self._json(HTTPStatus.OK if acknowledged else HTTPStatus.NOT_FOUND,{"acknowledged":acknowledged})
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR,"MONITOR_READ_FAILED","could not acknowledge notification")
            return
        if path not in {"/v1/chat", "/v1/chat/jobs"}:
            self._error(HTTPStatus.NOT_FOUND, "NOT_FOUND", "route does not exist")
            return
        try:
            body = self._read_json()
            message = body.get("message")
            session_id = body.get("session_id")
            if not isinstance(message, str):
                raise ValueError("message must be a string")
            if session_id is not None and not _valid_session_id(session_id):
                raise ValueError("session_id must be a 32-character hexadecimal string")
            if path == "/v1/chat/jobs":
                job = self.server.jobs.submit(message,session_id,body.get("request_id"),self.user_id)
                self._json(HTTPStatus.ACCEPTED,job)
            else:
                result = asyncio.run(asyncio.wait_for(self.server.manager.chat(message,session_id,self.user_id), self.server.request_timeout))
                self._json(HTTPStatus.OK,chat_payload(result))
        except JobConflictError as exc:
            self._error(HTTPStatus.CONFLICT,"REQUEST_CONFLICT",str(exc))
        except JobCapacityError:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE,"JOB_CAPACITY","too many pending requests")
        except asyncio.TimeoutError:
            self._error(HTTPStatus.GATEWAY_TIMEOUT,"JOB_TIMEOUT","request deadline exceeded")
        except (SessionNotFoundError,SessionAccessDeniedError):
            self._error(HTTPStatus.NOT_FOUND, "SESSION_NOT_FOUND", "session does not exist")
        except (ValueError, json.JSONDecodeError) as exc:
            self._error(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
        except Exception:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "INTERNAL_ERROR", "request failed")

    def do_DELETE(self) -> None:
        if not self._authorize_api_request():
            return
        path = urlparse(self.path).path
        if path.startswith("/v1/memories/"):
            repository = self.server.manager.agent.memory_repository
            if not self.user_id:
                self._error(HTTPStatus.UNAUTHORIZED,"USER_AUTH_REQUIRED","user authentication is required")
                return
            if repository is None:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE,"MEMORY_UNAVAILABLE","memory storage is disabled")
                return
            try:
                changed = repository.set_status(self.user_id,path.rsplit("/",1)[-1],"deleted")
                self._json(HTTPStatus.OK if changed else HTTPStatus.NOT_FOUND,{"deleted":changed})
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR,"MEMORY_DELETE_FAILED","could not delete memory")
            return
        monitor_id = _monitor_id_from_path(path)
        if monitor_id:
            store = self.server.manager.agent.monitor_store
            if store is None:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "MONITOR_UNAVAILABLE", "price monitor storage is disabled")
                return
            try:
                cancelled = store.cancel(monitor_id,user_id=self.user_id or "")
            except Exception:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "MONITOR_CANCEL_FAILED", "could not cancel price monitor")
                return
            if cancelled:
                self._json(HTTPStatus.OK, {"cancelled": True, "monitor_id": monitor_id})
            else:
                self._error(HTTPStatus.NOT_FOUND, "MONITOR_NOT_FOUND", "active price monitor does not exist")
            return
        session_id = _session_id_from_path(path)
        if not session_id:
            self._error(HTTPStatus.NOT_FOUND, "NOT_FOUND", "route does not exist")
            return
        try:
            deleted = self.server.manager.delete_session(session_id,self.user_id)
            if deleted:
                self.server.jobs.delete_session(session_id)
        except (SessionNotFoundError,SessionAccessDeniedError):
            self._error(HTTPStatus.NOT_FOUND,"SESSION_NOT_FOUND","session does not exist")
            return
        except Exception:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "SESSION_DELETE_FAILED", "could not delete session")
            return
        if deleted:
            self._json(HTTPStatus.OK, {"deleted": True, "session_id": session_id})
        else:
            self._error(HTTPStatus.NOT_FOUND, "SESSION_NOT_FOUND", "session does not exist")

    def _read_json(self) -> Dict[str, Any]:
        content_type = self.headers.get("Content-Type", "")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            raise ValueError("Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length <= 0 or length > 65536:
            raise ValueError("request body must be between 1 and 65536 bytes")
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("request JSON must be an object")
        return value

    def _json(self, status: HTTPStatus, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: HTTPStatus, code: str, message: str) -> None:
        self._json(status, {"error": {"code": code, "message": message}})

    def _cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", self.server.cors_origin)
        self.send_header("Vary", "Origin")

    def _authorize_api_request(self) -> bool:
        self.user_id = None
        expected = self.server.api_key
        authorization = self.headers.get("Authorization", "").strip()
        bearer = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        supplied = self.headers.get("X-EviPick-API-Key", "").strip()
        if not self.server.user_tokens and bearer:
            supplied = bearer
        if expected and not hmac.compare_digest(supplied.encode(),expected.encode()):
            self._error(HTTPStatus.UNAUTHORIZED,"UNAUTHORIZED","a valid service API key is required")
            return False
        if self.server.user_tokens:
            user_token = self.headers.get("X-EviPick-User-Token", "").strip() or bearer
            for token, user_id in self.server.user_tokens.items():
                if hmac.compare_digest(user_token.encode(),token.encode()):
                    self.user_id = user_id
                    return True
            self._error(HTTPStatus.UNAUTHORIZED,"USER_AUTH_REQUIRED","a valid user token is required")
            return False
        return True

    def log_message(self, format: str, *args: Any) -> None:
        # 标准访问日志会有意排除请求正文和凭据。
        print("%s - %s" % (self.address_string(), format % args))


def create_server(
    manager: ConversationManager,
    host: str = "127.0.0.1",
    port: int = 8000,
    cors_origin: str = "http://localhost:3000",
    api_key: str = "",
    **options: Any,
) -> EviPickHTTPServer:
    return EviPickHTTPServer((host, port), manager, cors_origin, api_key=api_key, **options)


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="EviPick multi-turn HTTP service")
    parser.add_argument("--host", default=os.environ.get("EVIPICK_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("EVIPICK_PORT", "8000")))
    parser.add_argument(
        "--mock",
        action="store_true",
        help="use local Mock data instead of the configured commerce source",
    )
    parser.add_argument("--source", dest="commerce_source", choices=["ebay", "mock"], help="override EVIPICK_COMMERCE_SOURCE")
    llm_group = parser.add_mutually_exclusive_group()
    llm_group.add_argument("--llm", dest="use_llm", action="store_true", help="enable LLM reasoning (default; retained for compatibility)")
    llm_group.add_argument("--no-llm", dest="use_llm", action="store_false", help="disable LLM reasoning")
    parser.set_defaults(use_llm=True)
    parser.add_argument("-v", "--verbose", action="store_true", help="print detailed redacted call logs")
    args = parser.parse_args()
    configure_logging(args.verbose)
    use_llm = args.use_llm
    agent = build_runtime_agent(
        use_llm=use_llm,
        use_mock=args.mock,
        commerce_source=args.commerce_source,
    )
    mysql_url = os.environ.get("EVIPICK_MYSQL_URL", "").strip()
    repository = MySQLSessionRepository(mysql_url) if mysql_url else None
    manager = ConversationManager(
        agent,
        max_turns=int(os.environ.get("EVIPICK_SESSION_MAX_TURNS", "30")),
        max_sessions=int(os.environ.get("EVIPICK_MAX_SESSIONS", "1000")),
        session_ttl_seconds=int(
            os.environ.get("EVIPICK_SESSION_TTL_SECONDS", str(24 * 60 * 60))
        ),
        repository=repository,
    )
    if os.environ.get("EVIPICK_PERSONA_MODE", "").strip().lower() in {"1", "true", "yes", "on"}:
        from ..persona.flow import PersonaFlow
        from ..persona.metrics import get_default_metrics_store

        manager = PersonaFlow(manager, metrics=get_default_metrics_store())
    api_key = os.environ.get("EVIPICK_API_KEY", "").strip()
    if not api_key and not _is_loopback_host(args.host):
        raise SystemExit(
            "EVIPICK_API_KEY is required when EVIPICK_HOST is not a loopback address"
        )
    user_tokens = json.loads(os.environ.get("EVIPICK_USER_TOKENS_JSON", "{}"))
    if not isinstance(user_tokens,dict):
        raise SystemExit("EVIPICK_USER_TOKENS_JSON must be an object mapping tokens to stable user UUIDs")
    if mysql_url and user_tokens:
        identities = MySQLIdentityRepository(mysql_url)
        identities.initialize()
        user_tokens = {token:identities.resolve_or_create("api_token",str(uuid.UUID(subject))) for token,subject in user_tokens.items()}
    server = create_server(
        manager,
        user_tokens=user_tokens,
        jobs_path=os.environ.get("EVIPICK_JOBS_DB",str(Path(__file__).resolve().parents[2] / ".evipick" / "chat_jobs.sqlite3")),
        request_timeout=float(os.environ.get("EVIPICK_REQUEST_TIMEOUT_SECONDS","110")),
        monitor_interval_seconds=float(os.environ.get("EVIPICK_MONITOR_INTERVAL_SECONDS","3600")),
        host=args.host,
        port=args.port,
        cors_origin=os.environ.get("EVIPICK_CORS_ORIGIN", "http://localhost:3000"),
        api_key=api_key,
    )
    print("EviPick Agent listening on http://%s:%d" % server.server_address)
    print("Data source: %s" % agent.data_source)
    print("Reasoning: %s" % ("LLM Goal + dynamic Planner" if use_llm else "rule/template fallback"))
    print("Press Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping EviPick Agent...")
    finally:
        server.server_close()


def _session_id_from_path(path: str) -> Optional[str]:
    prefix = "/v1/sessions/"
    value = path[len(prefix) :] if path.startswith(prefix) else ""
    return value if _valid_session_id(value) else None


def _monitor_id_from_path(path: str) -> Optional[str]:
    prefix = "/v1/monitors/"
    value = path[len(prefix) :] if path.startswith(prefix) else ""
    return value if len(value) == 16 and all(character in "0123456789abcdef" for character in value.lower()) else None


def _history_sku_from_path(path: str) -> Optional[str]:
    prefix = "/v1/prices/"
    suffix = "/history"
    if not path.startswith(prefix) or not path.endswith(suffix):
        return None
    value = unquote(path[len(prefix) : -len(suffix)])
    if not 1 <= len(value) <= 64:
        return None
    return value if all(character.isalnum() or character in "_-|" for character in value) else None


def _valid_session_id(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 32 and all(
        character in "0123456789abcdef" for character in value.lower()
    )


def _is_loopback_host(host: str) -> bool:
    return host.strip().lower() in {"127.0.0.1", "localhost", "::1"}


if __name__ == "__main__":
    main()
