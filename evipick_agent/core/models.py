from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import (
    Any,
    Dict,
    List,
    Optional,
)


class Intent(str, Enum):
    PRODUCT_RECOMMEND = "product_recommend"
    PRICE_COMPARE = "price_compare"
    TIMING_ADVICE = "timing_advice"
    PRICE_MONITOR_SET = "price_monitor_set"
    BUDGET_ALLOCATE = "budget_allocate"
    OPEN_ENDED = "open_ended"


class TimingScore(str, Enum):
    BUY_NOW = "buy_now"
    OK_TO_BUY = "ok_to_buy"
    WAIT = "wait"
    STRONGLY_WAIT = "strongly_wait"


@dataclass(frozen=True)
class Route:
    intent: Intent
    mode: str
    tools: List[str]
    max_steps: int
    template: Optional[str] = None
    confidence: float = 1.0


@dataclass
class Goal:
    raw_text: str
    intent: Intent
    category: Optional[str] = None
    keyword: Optional[str] = None
    budget_min_cents: Optional[int] = None
    budget_max_cents: Optional[int] = None
    features: List[str] = field(default_factory=list)
    target_price_cents: Optional[int] = None
    max_steps: int = 8
    platform: Optional[str] = None
    search_query: Optional[str] = None
    currency: Optional[str] = None
    action_type: str = "read"


@dataclass(frozen=True)
class Ref:
    """引用上游步骤结果，并可选择其中的嵌套字段。"""

    step_id: str
    path: str


@dataclass
class PlanStep:
    step_id: str
    tool: str
    args: Dict[str, Any]
    depends_on: List[str]
    sub_question: str
    critical: bool = True


@dataclass
class Plan:
    steps: List[PlanStep]


@dataclass(frozen=True)
class Violation:
    code: str
    step_id: Optional[str] = None
    detail: Optional[str] = None


@dataclass
class ExecutionResult:
    outputs: Dict[str, Any]
    errors: Dict[str, str] = field(default_factory=dict)
    error_details: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    executed_steps: List[str] = field(default_factory=list)
    reused_steps: List[str] = field(default_factory=list)
    partial: bool = False

    @property
    def critical_errors(self) -> Dict[str, Dict[str, Any]]:
        return {
            step_id: detail
            for step_id, detail in self.error_details.items()
            if detail.get("critical") is True
        }


@dataclass
class Answer:
    text: str
    timing_conclusion: Optional[TimingScore] = None


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str
    value: Optional[str] = None


@dataclass
class Verdict:
    passed: bool
    issues: List[Issue] = field(default_factory=list)


@dataclass
class AgentResponse:
    run_id: str
    intent: Intent
    answer: str
    verified: bool
    issues: List[Issue]
    trace: Dict[str, Any]
