from contextvars import ContextVar
from typing import Callable, Optional

progress_callback: ContextVar[Optional[Callable[[str], None]]] = ContextVar("job_progress", default=None)

def report_progress(stage: str) -> None:
    callback = progress_callback.get()
    if callback:
        callback(stage)
