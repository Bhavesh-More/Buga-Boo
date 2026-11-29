"""``DECIDER=off``: no second opinion.

The rules are the deterministic pipeline (triage risk, reproduce, blame, contract, gateway).
They always run; this provider only says "no second opinion".
"""

from __future__ import annotations

from bugaboo.decider.schema import DecideRequest, InjectionRequest
from bugaboo.decisions.provider import DecisionAnswer, FallbackReason, InjectionAnswer


class RulesOnlyProvider:
    name = "rules"

    async def decide(self, request: DecideRequest) -> DecisionAnswer:
        return DecisionAnswer(provider="rules", error=FallbackReason.DISABLED.value)

    async def score_injection(self, request: InjectionRequest) -> InjectionAnswer:
        return InjectionAnswer(provider="rules", error=FallbackReason.DISABLED.value)
