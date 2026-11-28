"""The Gateway object: checks every rule, records the intent, executes, logs and meters.

Build plan: "Technical architecture" ("The orchestrator proposes actions. The gateway alone
executes, logs and meters them.").
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.actions import ActionPlan, ActionProposal
from bugaboo.gateway.intents import Intent
from bugaboo.gateway.rules import Decision


class GatewayResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    decisions: tuple[Decision, ...]
    intent: Intent | None = None


class Gateway:
    """Holds the forge token (read from the secrets file, never from the worker)."""

    async def submit(self, proposal: ActionProposal, plan: ActionPlan) -> GatewayResult:
        """Run every rule; on all-ALLOW record an intent and execute it; trace each step."""
        raise NotImplementedError("TODO(C11)")
