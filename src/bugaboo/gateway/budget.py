"""Per-run budgets: tokens, dollars, attempts, wall time, diff lines. Enforced here, not in prompts.

Build plan: "Functional specification" (Budgets) and the SAFETY.md template (BUDGET_*).
"""

from __future__ import annotations

import time

from pydantic import BaseModel

from bugaboo.gateway.rules import Decision, RuleId


class BudgetLimits(BaseModel):
    tokens: int
    usd: float
    attempts: int
    wall_time_s: int
    diff_lines: int


class BudgetUsage(BaseModel):
    tokens: int = 0
    usd: float = 0.0
    attempts: int = 0
    wall_time_s: float = 0.0
    diff_lines: int = 0


def check_budget(usage: BudgetUsage, limits: BudgetLimits) -> Decision:
    """May another unit of work start? Consumables deny at the limit (>=); a diff denies only
    when it is larger than its cap (>). First exceeded rule wins, in a fixed order."""
    if usage.tokens >= limits.tokens:
        return Decision.deny(RuleId.BUDGET_TOKENS, f"{usage.tokens} tokens used of {limits.tokens}")
    if usage.usd >= limits.usd:
        return Decision.deny(RuleId.BUDGET_USD, f"${usage.usd:.4f} spent of ${limits.usd:.2f}")
    if usage.attempts >= limits.attempts:
        return Decision.deny(
            RuleId.BUDGET_ATTEMPTS, f"{usage.attempts} attempts of {limits.attempts}"
        )
    if usage.wall_time_s >= limits.wall_time_s:
        return Decision.deny(
            RuleId.BUDGET_WALL_TIME, f"{usage.wall_time_s:.0f}s elapsed of {limits.wall_time_s}s"
        )
    if usage.diff_lines > limits.diff_lines:
        return Decision.deny(
            RuleId.BUDGET_DIFF_LINES, f"{usage.diff_lines} changed lines > cap {limits.diff_lines}"
        )
    return Decision.allow()


class BudgetExhaustedError(Exception):
    def __init__(self, decision: Decision) -> None:
        super().__init__(decision.reason)
        self.decision = decision


class Meter:
    """Running usage for one run: what it already spent plus what this stage spends."""

    def __init__(
        self, limits: BudgetLimits, *, started: float, tokens: int = 0, usd: float = 0.0
    ) -> None:
        self.limits = limits
        self.started = started
        self.tokens = tokens
        self.usd = usd
        self.attempts = 0
        self._now = time.monotonic

    def add(self, tokens: int, usd: float) -> None:
        self.tokens += tokens
        self.usd = round(self.usd + usd, 6)

    def usage(self) -> BudgetUsage:
        return BudgetUsage(
            tokens=self.tokens,
            usd=self.usd,
            attempts=self.attempts,
            wall_time_s=self._now() - self.started,
        )

    def require(self) -> None:
        """Raise ``BudgetExhaustedError`` if no further unit of work may start."""
        decision = check_budget(self.usage(), self.limits)
        if decision.rule is not None:
            raise BudgetExhaustedError(decision)
