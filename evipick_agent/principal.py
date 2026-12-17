from contextlib import nullcontext
from contextvars import ContextVar
from typing import Any, Callable

current_user_id: ContextVar[str] = ContextVar("evipick_user_id", default="")
# Local persistence must not race session deletion after an awaited tool/LLM call.
current_write_guard: ContextVar[Callable[[], Any]] = ContextVar("evipick_write_guard", default=nullcontext)
