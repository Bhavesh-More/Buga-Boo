"""Per-run budgets: tokens, dollars, attempts, wall time, diff lines. Enforced here, not in prompts.

Build plan: "Functional specification" (Budgets) and the SAFETY.md template (BUDGET_*).
"""

from __future__ import annotations

from pydantic import BaseModel

from bugaboo.gateway.rules import Decision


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
    """BUDGET_TOKENS / BUDGET_USD / BUDGET_ATTEMPTS / BUDGET_WALL_TIME / BUDGET_DIFF_LINES."""
    raise NotImplementedError("TODO(C16)")
