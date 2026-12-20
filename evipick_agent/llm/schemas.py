from __future__ import annotations

from dataclasses import dataclass, field
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Tuple,
)


@dataclass(frozen=True)
class LLMMessage:
    role: str
    content: str
    images: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.role not in {"system", "developer", "user", "assistant"}:
            raise ValueError("unsupported LLM message role: %s" % self.role)
        if not self.content:
            raise ValueError("LLM message content must not be empty")


@dataclass
class LLMResponse:
    provider: str
    model: str
    text: str
    response_id: Optional[str] = None
    finish_reason: Optional[str] = None
    usage: Dict[str, int] = field(default_factory=dict)
    raw: Optional[Dict[str, Any]] = field(default=None, repr=False)


class LLMProviderError(RuntimeError):
    def __init__(
        self,
        provider: str,
        message: str,
        status_code: Optional[int] = None,
        retryable: bool = False,
    ) -> None:
        super().__init__("%s: %s" % (provider, message))
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable


JsonSchema = Dict[str, Any]
Messages = List[LLMMessage]

