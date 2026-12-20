from __future__ import annotations

from dataclasses import dataclass, field
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
)

from .models import Ref, Violation

ToolHandler = Callable[..., Awaitable[Dict[str, Any]]]


@dataclass
class ToolSpec:
    name: str
    description: str
    handler: ToolHandler
    required: List[str] = field(default_factory=list)
    risk_level: str = "READ"
    rate_limit_per_minute: Optional[int] = None
    max_items: Dict[str, int] = field(default_factory=dict)

    def validate_args(self, args: Dict[str, Any], step_id: str) -> List[Violation]:
        issues: List[Violation] = []
        for key in self.required:
            if key not in args:
                issues.append(Violation("MISSING_ARGUMENT", step_id, key))
        for key, maximum in self.max_items.items():
            value = args.get(key)
            if isinstance(value, Ref):
                continue
            if isinstance(value, (list, tuple)) and len(value) > maximum:
                issues.append(Violation("TOO_MANY_ITEMS", step_id, key))
        return issues


class ToolRegistry:
    def __init__(self) -> None:
        self._specs: Dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError("duplicate tool: %s" % spec.name)
        self._specs[spec.name] = spec

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._specs.get(name)

    def names(self) -> List[str]:
        return sorted(self._specs)

