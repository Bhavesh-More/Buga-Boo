"""The Gateway: checks every rule, records the intent, executes once, logs and meters.

Build plan: "Technical architecture" ("The orchestrator proposes actions. The gateway alone
executes, logs and meters them.") and WOW feature 2. Runs in the API process, which is the only
process holding the forge token. Every verdict and execution is written into the run's trace
with actor ``gateway``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from bugaboo.forge.client import ForgeError
from bugaboo.gateway.actions import ActionKind, ActionProposal, GateContext
from bugaboo.gateway.executors import ExecutionError, Executor
from bugaboo.gateway.intents import Intent, IntentStatus, SqliteIntentStore
from bugaboo.gateway.policy import RULES
from bugaboo.gateway.rules import Decision, RuleId, Verdict
from bugaboo.log import get_logger
from bugaboo.pipeline.diffstat import DiffError, parse_diff
from bugaboo.trace.chain import TraceWriter

log = get_logger(__name__)


class GatewayResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: Verdict
    decisions: tuple[Decision, ...]
    intent: Intent
    result: dict[str, Any] | None = None
    error: str | None = None


def touched_paths(proposal: ActionProposal) -> tuple[tuple[str, ...], Decision | None]:
    """Paths a proposal writes, computed from its diff (never from caller claims)."""
    if proposal.kind is not ActionKind.PUSH_COMMIT:
        return (), None
    if not proposal.diff:
        return (), Decision.deny(RuleId.CONTRACT_SCOPE, "push without a diff")
    try:
        stat = parse_diff(proposal.diff)
    except DiffError as exc:
        return (), Decision.deny(RuleId.CONTRACT_SCOPE, f"unparseable diff: {exc}")
    if stat.unsafe:
        return stat.touched, Decision.deny(
            RuleId.CONTRACT_SCOPE, f"unsafe paths in diff: {', '.join(stat.unsafe)}"
        )
    if stat.special:
        return stat.touched, Decision.deny(
            RuleId.CONTRACT_SCOPE, f"symlink or submodule change: {', '.join(stat.special)}"
        )
    return stat.touched, None


def evaluate(proposal: ActionProposal, ctx: GateContext) -> tuple[tuple[str, ...], list[Decision]]:
    paths, invalid = touched_paths(proposal)
    decisions = [rule(proposal, paths, ctx) for rule in RULES]
    if invalid is not None:
        decisions.append(invalid)
    return paths, decisions


class Gateway:
    def __init__(self, intents: SqliteIntentStore, executor: Executor, trace_dir: Path) -> None:
        self.intents = intents
        self.executor = executor
        self.trace_dir = trace_dir

    async def _trace(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        writer = TraceWriter(self.trace_dir / f"{run_id}.jsonl", run_id)
        await asyncio.to_thread(writer.append, kind, "gateway", data)

    async def _execute(self, proposal: ActionProposal, intent: Intent) -> dict[str, Any]:
        if proposal.kind is ActionKind.POST_COMMENT:
            return await self.executor.comment(
                proposal.repo, proposal.pr_number, proposal.body or "", intent.idempotency_key
            )
        if proposal.kind is ActionKind.SET_STATUS:
            return await self.executor.status(
                proposal.repo,
                proposal.target_sha or proposal.head_sha,
                proposal.state or "pending",
                proposal.description or "",
            )
        if proposal.kind is ActionKind.PUSH_COMMIT:
            return await self.executor.push(
                proposal.repo,
                proposal.branch or "",
                proposal.head_sha,
                proposal.diff or "",
                proposal.commit_message or "fix",
            )
        raise ExecutionError(f"{proposal.kind.value} is not supported yet")

    async def pushed_commits(self, run_id: str) -> set[str]:
        """Commits this gateway itself pushed for the run (valid status targets)."""
        intents = await self.intents.for_run(run_id)
        return {
            str(i.result["commit"])
            for i in intents
            if i.status is IntentStatus.EXECUTED and i.result and "commit" in i.result
        }

    async def submit(self, proposal: ActionProposal, ctx: GateContext) -> GatewayResult:
        """Rules first, then the intent, then execution exactly once."""
        paths, decisions = evaluate(proposal, ctx)
        denied = [d for d in decisions if d.verdict is Verdict.DENY]
        intent = await self.intents.record(proposal)
        verdict = Verdict.DENY if denied else Verdict.ALLOW
        await self._trace(
            proposal.run_id,
            "gateway_verdict",
            {
                "kind": proposal.kind.value,
                "verdict": verdict.value,
                "rules": [d.rule.value for d in denied if d.rule],
                "reasons": [d.reason for d in denied],
                "paths": list(paths),
                "intent_id": intent.intent_id,
            },
        )
        if intent.status is IntentStatus.EXECUTED:
            await self._trace(
                proposal.run_id,
                "intent_reused",
                {"intent_id": intent.intent_id, "result": intent.result},
            )
            return GatewayResult(
                verdict=verdict, decisions=tuple(decisions), intent=intent, result=intent.result
            )
        if denied:
            intent = await self.intents.transition(
                intent.intent_id,
                IntentStatus.DENIED,
                {"rules": [d.rule.value for d in denied if d.rule]},
            )
            log.warning(
                "gateway.deny",
                run_id=proposal.run_id,
                kind=proposal.kind.value,
                rules=[d.rule.value for d in denied if d.rule],
            )
            return GatewayResult(verdict=verdict, decisions=tuple(decisions), intent=intent)
        try:
            result = await self._execute(proposal, intent)
        except (ExecutionError, ForgeError, ValueError) as exc:
            intent = await self.intents.transition(
                intent.intent_id, IntentStatus.FAILED, {"error": str(exc)[:300]}
            )
            await self._trace(
                proposal.run_id,
                "intent_failed",
                {
                    "intent_id": intent.intent_id,
                    "error": type(exc).__name__,
                    "message": str(exc)[:300],
                },
            )
            return GatewayResult(
                verdict=verdict,
                decisions=tuple(decisions),
                intent=intent,
                error=f"{type(exc).__name__}: {str(exc)[:200]}",
            )
        intent = await self.intents.transition(intent.intent_id, IntentStatus.EXECUTED, result)
        await self._trace(
            proposal.run_id,
            "intent_executed",
            {"intent_id": intent.intent_id, "kind": proposal.kind.value, "result": result},
        )
        log.info("gateway.executed", run_id=proposal.run_id, kind=proposal.kind.value)
        return GatewayResult(
            verdict=verdict, decisions=tuple(decisions), intent=intent, result=result
        )
