"""The Gateway: checks every rule, records the intent, executes once, logs and meters.

Build plan: "Technical architecture" ("The orchestrator proposes actions. The gateway alone
executes, logs and meters them.") and WOW feature 2. Runs in the API process, which is the only
process holding the forge token. Every verdict and execution is written into the run's trace
with actor ``gateway``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from bugaboo.forge.client import ForgeError
from bugaboo.gateway.actions import ActionKind, ActionProposal, GateContext
from bugaboo.gateway.executors import ExecutionError, Executor
from bugaboo.gateway.intents import Claim, Intent, IntentStatus, SqliteIntentStore
from bugaboo.gateway.policy import RULES
from bugaboo.gateway.rules import Decision, RuleId, Verdict
from bugaboo.kill.auto import (
    AutoRule,
    AutoStop,
    counts_as_policy_denial,
    should_stop_after_denials,
)
from bugaboo.kill.switch import KillFlagUnavailableError, KillLevel, KillStore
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


HeadOf = Callable[[str, int], Awaitable[str]]
MessageOf = Callable[[str, str], Awaitable[str | None]]  # (repo, commit sha) -> commit message
KILL_RULE = {
    KillLevel.PAUSE: RuleId.KILL_PAUSED,
    KillLevel.STOP: RuleId.KILL_STOPPED,
    KillLevel.REVOKE: RuleId.KILL_REVOKED,
}
FINAL_RULE = {
    IntentStatus.LAPSED: RuleId.HEAD_MOVED,
    IntentStatus.CANCELLED: RuleId.KILL_STOPPED,
    IntentStatus.DENIED: RuleId.INTENT_DUPLICATE,
}


class Gateway:
    def __init__(
        self,
        intents: SqliteIntentStore,
        executor: Executor,
        trace_dir: Path,
        head_of: HeadOf | None = None,
        kill: KillStore | None = None,
    ) -> None:
        self.kill = kill  # the shared kill flag, re-read just before every execution
        self.intents = intents
        self.executor = executor
        self.trace_dir = trace_dir
        self.head_of = head_of  # fresh forge read of a PR's head, just before executing
        self.auto_stop: AutoStop | None = None  # set by the API once the kill switch exists
        self._after_stop: set[str] = set()  # runs whose K-001 already fired

    async def lapse_for_new_head(self, repo: str, pr_number: int, head_sha: str) -> list[Intent]:
        """A PR got a new head: open intents of other heads lapse; each lapse goes into the trace
        of the run it belonged to."""
        lapsed = await self.intents.lapse_other_heads(repo, pr_number, head_sha)
        for intent in lapsed:
            await self._trace(
                intent.run_id,
                "intent_lapsed",
                {
                    "intent_id": intent.intent_id,
                    "kind": intent.kind,
                    "intent_head": intent.head_sha,
                    "new_head": head_sha,
                },
            )
        return lapsed

    async def _head_moved(self, proposal: ActionProposal) -> Decision | None:
        """Execute-time re-check: the PR head must still be the intent's head (or our push)."""
        if self.head_of is None:
            return None
        current = await self.head_of(proposal.repo, proposal.pr_number)
        allowed = {proposal.head_sha} | await self.pushed_commits(proposal.run_id)
        if current in allowed:
            return None
        return Decision.deny(
            RuleId.HEAD_MOVED,
            f"PR head moved to {current[:12]} (intent is for {proposal.head_sha[:12]})",
        )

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

    async def _last_checks(
        self, proposal: ActionProposal, intent: Intent
    ) -> tuple[Decision, Intent] | None:
        """Just before executing: the kill flag, the PR head, then the kill flag again (the head
        read is a network call a kill can land during)."""
        killed = await self._killed(proposal, intent)
        if killed is not None:
            return killed
        moved = await self._head_moved(proposal)
        if moved is not None:
            intent = await self.intents.transition(
                intent.intent_id, IntentStatus.LAPSED, {"reason": moved.reason}
            )
            await self._trace(
                proposal.run_id,
                "intent_lapsed",
                {
                    "intent_id": intent.intent_id,
                    "kind": proposal.kind.value,
                    "reason": moved.reason,
                },
            )
            return moved, intent
        return await self._killed(proposal, intent)

    async def _fenced(
        self,
        proposal: ActionProposal,
        intent: Intent,
        decisions: list[Decision],
        claim: Claim,
        level: str,
    ) -> GatewayResult:
        """The durable fence refused the claim (the fast Redis check had not seen the kill yet).
        stop/revoke already cancelled the intent inside the claim transaction; pause holds it."""
        now = await self.intents.get(intent.intent_id)
        rule = KILL_RULE[KillLevel(level)]
        halted = claim is Claim.STOPPED
        if halted:
            await self._write_after_stop(proposal.run_id, proposal.kind.value)
        await self._trace(
            proposal.run_id,
            "intent_cancelled" if halted else "intent_held",
            {
                "intent_id": now.intent_id,
                "kind": proposal.kind.value,
                "kill": level,
                "fenced": True,
            },
        )
        log.warning("gateway.fenced", run_id=proposal.run_id, kind=proposal.kind.value, level=level)
        return GatewayResult(
            verdict=Verdict.DENY,
            decisions=(*decisions, Decision.deny(rule, f"kill switch: {level}")),
            intent=now,
        )

    async def _auto(self, run_id: str, rule: AutoRule, detail: str) -> None:
        """Fire an automatic STOP. Never raises: a failed stop must not crash a denial."""
        if self.auto_stop is None:
            return
        try:
            await self.auto_stop(run_id, rule, detail)
        except (OSError, RuntimeError, ValueError) as exc:  # the stop is best effort
            log.exception("gateway.auto_stop_failed", rule=rule.value, error=type(exc).__name__)

    async def _write_after_stop(self, run_id: str, kind: str) -> None:
        """K-001: something tried to write after the run was stopped. Once per run."""
        if run_id not in self._after_stop:
            self._after_stop.add(run_id)
            await self._auto(run_id, AutoRule.K001, f"a {kind} was attempted after the stop")

    async def reconcile(self, message_of: MessageOf | None = None) -> list[Intent]:
        """After a restart: an intent that was EXECUTING has an unknown outcome. Ask the forge.

        - push: PR head unchanged -> it never landed (FAILED, may be retried); head changed and
          the head commit carries our ``Bugaboo-Run`` trailer -> it landed (EXECUTED); changed by
          someone else -> LAPSED.
        - comment / status: both are idempotent re-writes, so FAILED (a retry is safe).
        A forge error leaves it OUTCOME_UNKNOWN for the next start.
        """
        resolved: list[Intent] = []
        for intent, proposal in await self.intents.mark_unknown():
            try:
                status, result = await self._resolve_unknown(proposal, message_of)
            except (ForgeError, ExecutionError) as exc:
                await self._trace(
                    proposal.run_id,
                    "reconcile_failed",
                    {"intent_id": intent.intent_id, "error": type(exc).__name__},
                )
                continue
            done = await self.intents.transition(intent.intent_id, status, result)
            await self._trace(
                proposal.run_id,
                "intent_reconciled",
                {"intent_id": intent.intent_id, "kind": intent.kind, "status": status.value},
            )
            resolved.append(done)
        return resolved

    async def _resolve_unknown(
        self, proposal: ActionProposal, message_of: MessageOf | None
    ) -> tuple[IntentStatus, dict[str, Any]]:
        if proposal.kind is not ActionKind.PUSH_COMMIT:
            return IntentStatus.FAILED, {"reconciled": "idempotent write; a retry is safe"}
        if self.head_of is None:
            raise ExecutionError("no forge reader to reconcile a push")
        current = await self.head_of(proposal.repo, proposal.pr_number)
        if current == proposal.head_sha:
            return IntentStatus.FAILED, {"reconciled": "the push never landed"}
        message = await message_of(proposal.repo, current) if message_of else None
        if message and f"Bugaboo-Run: {proposal.run_id}" in message:
            return IntentStatus.EXECUTED, {"commit": current, "reconciled": True}
        return IntentStatus.LAPSED, {"reconciled": "the branch moved on without this push"}

    async def _killed(
        self, proposal: ActionProposal, intent: Intent
    ) -> tuple[Decision, Intent] | None:
        """KILL_*: the last check before a write. stop/revoke cancel the intent (final);
        pause holds it (it stays PENDING and may run after a resume)."""
        try:
            state = await self.kill.get(proposal.run_id) if self.kill is not None else None
        except KillFlagUnavailableError:  # fail closed but recoverable: hold, do not cancel
            await self._trace(
                proposal.run_id,
                "intent_held",
                {"intent_id": intent.intent_id, "kill": "unreadable"},
            )
            return Decision.deny(RuleId.KILL_PAUSED, "kill flag unreadable; write held"), intent
        if state is None:
            return None
        rule = KILL_RULE[state.level]
        if state.halts:
            intent = await self.intents.transition(
                intent.intent_id, IntentStatus.CANCELLED, {"kill": state.level.value}
            )
            await self._write_after_stop(proposal.run_id, proposal.kind.value)
        await self._trace(
            proposal.run_id,
            "intent_cancelled" if state.halts else "intent_held",
            {"intent_id": intent.intent_id, "kind": proposal.kind.value, "kill": state.level.value},
        )
        log.warning(
            "gateway.killed",
            run_id=proposal.run_id,
            kind=proposal.kind.value,
            level=state.level.value,
        )
        return Decision.deny(rule, f"kill switch: {state.level.value}"), intent

    async def _settled(
        self,
        proposal: ActionProposal,
        intent: Intent,
        verdict: Verdict,
        decisions: list[Decision],
    ) -> GatewayResult | None:
        """An intent that must not be executed now: already executed (return its result), final
        (never runs), in flight in another submit, or waiting for an approval."""
        if intent.status is IntentStatus.EXECUTED:
            await self._trace(
                proposal.run_id,
                "intent_reused",
                {"intent_id": intent.intent_id, "result": intent.result},
            )
            return GatewayResult(
                verdict=verdict, decisions=tuple(decisions), intent=intent, result=intent.result
            )
        why = {
            **{s: (rule, f"intent is {s.value}; never executed") for s, rule in FINAL_RULE.items()},
            IntentStatus.EXECUTING: (RuleId.INTENT_DUPLICATE, "intent is already executing"),
            IntentStatus.APPROVAL_WAIT: (
                RuleId.RISK_HIGH,
                "intent waits for a maintainer's approval",
            ),
        }.get(intent.status)
        if why is None:
            return None
        await self._trace(
            proposal.run_id,
            "intent_final" if intent.status in FINAL_RULE else "intent_not_executed",
            {"intent_id": intent.intent_id, "status": intent.status.value},
        )
        return GatewayResult(
            verdict=Verdict.DENY, decisions=(*decisions, Decision.deny(*why)), intent=intent
        )

    async def _refuse(
        self,
        proposal: ActionProposal,
        intent: Intent,
        decisions: list[Decision],
        denied: list[Decision],
    ) -> GatewayResult:
        """A denial is final (DENIED) — except a verified but risky push, which is parked as
        APPROVAL_WAIT until a maintainer approves it (C24)."""
        rules = [d.rule.value for d in denied if d.rule]
        if proposal.needs_approval and {d.rule for d in denied} == {RuleId.RISK_HIGH}:
            intent = await self.intents.transition(
                intent.intent_id, IntentStatus.APPROVAL_WAIT, {"waiting_for": "approval"}
            )
            await self._trace(
                proposal.run_id,
                "approval_wait",
                {"intent_id": intent.intent_id, "head_sha": proposal.head_sha},
            )
        else:
            intent = await self.intents.transition(
                intent.intent_id, IntentStatus.DENIED, {"rules": rules}
            )
            log.warning(
                "gateway.deny", run_id=proposal.run_id, kind=proposal.kind.value, rules=rules
            )
            if counts_as_policy_denial(d.rule for d in denied if d.rule):  # K-002
                denied_so_far = await self.intents.denied_count(proposal.run_id)
                if should_stop_after_denials(denied_so_far):
                    await self._auto(
                        proposal.run_id, AutoRule.K002, f"{denied_so_far} policy denials in one run"
                    )
        return GatewayResult(verdict=Verdict.DENY, decisions=tuple(decisions), intent=intent)

    async def pushed_commits(self, run_id: str) -> set[str]:
        """Commits this gateway itself pushed for the run (valid status targets)."""
        intents = await self.intents.for_run(run_id)
        return {
            str(i.result["commit"])
            for i in intents
            if i.status is IntentStatus.EXECUTED and i.result and "commit" in i.result
        }

    async def _gate(
        self,
        proposal: ActionProposal,
        intent: Intent,
        verdict: Verdict,
        decisions: list[Decision],
    ) -> GatewayResult | None:
        """The last checks, then the claim. A result means: do not execute; None means this
        submit now owns the write (the intent is EXECUTING)."""
        stopped = await self._last_checks(proposal, intent)
        if stopped is not None:
            return GatewayResult(
                verdict=Verdict.DENY, decisions=(*decisions, stopped[0]), intent=stopped[1]
            )
        claim, level = await self.intents.claim_fenced(intent.intent_id)
        if claim in {Claim.STOPPED, Claim.HELD}:  # a stop landed after the checks above
            return await self._fenced(proposal, intent, decisions, claim, level or "stop")
        if claim is Claim.LOST:  # someone else got it first
            now = await self.intents.get(intent.intent_id)
            return await self._settled(proposal, now, verdict, decisions) or GatewayResult(
                verdict=Verdict.DENY, decisions=tuple(decisions), intent=now
            )
        return None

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
        settled = await self._settled(proposal, intent, verdict, decisions)
        if settled is not None:
            return settled
        if denied:
            return await self._refuse(proposal, intent, decisions, denied)
        try:
            blocked = await self._gate(proposal, intent, verdict, decisions)
            if blocked is not None:
                return blocked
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
