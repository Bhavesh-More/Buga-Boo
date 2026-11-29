"""Write fencing (feature 4): no write can start after a stop was acknowledged, and a write
caught by a crash is reconciled, never repeated blindly.

The kill flag in Redis is only a fast path. These tests blind it (`BlindKillStore` always says
"nothing engaged", like a Redis outage or lag) so that only the durable fence in SQLite, read
inside the same transaction that claims an intent, can stop a write.
"""

from __future__ import annotations

import asyncio
import itertools
import random
from pathlib import Path
from typing import Any

import pytest

from bugaboo.forge.client import ForgeError
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.executors import ExecutionError
from bugaboo.gateway.gateway import Gateway, GatewayResult
from bugaboo.gateway.intents import Claim, IntentStatus, SqliteIntentStore
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.kill.switch import KillLevel, KillState, KillSwitch, MemoryKillStore
from tests.policy.test_policy import CTX
from tests.unit.fakes import HEAD, REPO

RUN = "run-fence"


class BlindKillStore(MemoryKillStore):
    """The Redis flag as seen during an outage: always 'nothing engaged'."""

    async def get(self, run_id: str | None = None) -> KillState | None:
        return None


class Recorder:
    """An executor that stamps the moment each write starts, on a shared counter."""

    def __init__(self, counter: itertools.count[int], delay: float = 0.0) -> None:
        self.counter = counter
        self.delay = delay
        self.starts: list[int] = []

    async def comment(self, repo: str, pr: int, body: str, idem_key: str) -> dict[str, Any]:
        self.starts.append(next(self.counter))
        if self.delay:
            await asyncio.sleep(self.delay)
        return {"comment_id": len(self.starts)}

    async def status(self, repo: str, sha: str, state: str, description: str) -> dict[str, Any]:
        raise AssertionError("not used")

    async def push(
        self, repo: str, branch: str, head_sha: str, diff: str, message: str
    ) -> dict[str, Any]:
        raise AssertionError("not used")


def proposal(run: str = RUN, body: str = "evidence") -> ActionProposal:
    return ActionProposal(
        kind=ActionKind.POST_COMMENT,
        run_id=run,
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        body=body,
    )


class Rig:
    def __init__(self, tmp_path: Path, *, blind: bool = True, delay: float = 0.0) -> None:
        self.counter: itertools.count[int] = itertools.count(1)
        self.exec = Recorder(self.counter, delay)
        self.intents = SqliteIntentStore(tmp_path / "db.sqlite")
        self.store = BlindKillStore() if blind else MemoryKillStore()
        self.gateway = Gateway(self.intents, self.exec, tmp_path / "traces", kill=self.store)  # type: ignore[arg-type]
        self.switch = KillSwitch(self.store, self.intents, tmp_path / "traces")

    async def stop(self, level: KillLevel = KillLevel.STOP, run: str | None = RUN) -> int:
        """Engage and return the counter value taken right after the acknowledgement."""
        await self.switch.engage(level, run)
        return next(self.counter)


async def test_a_stop_between_the_checks_and_the_claim_blocks_the_write(tmp_path: Path) -> None:
    """The exact hole: the fast check saw no kill, then a stop lands, then the claim runs."""
    rig = Rig(tmp_path)
    reached, go = asyncio.Event(), asyncio.Event()
    real = rig.intents._claim

    def paused_claim(intent_id: str) -> Any:
        # Runs in a worker thread: wait (on the loop's behalf) until the stop is acknowledged.
        asyncio.run_coroutine_threadsafe(_set(reached), loop).result()
        asyncio.run_coroutine_threadsafe(go.wait(), loop).result()
        return real(intent_id)

    async def _set(event: asyncio.Event) -> None:
        event.set()

    loop = asyncio.get_running_loop()
    rig.intents._claim = paused_claim  # type: ignore[method-assign]
    submit = asyncio.create_task(rig.gateway.submit(proposal(), CTX))
    await reached.wait()  # the submit passed every check and is about to claim
    await rig.stop()  # the stop is fully acknowledged here
    go.set()
    result: GatewayResult = await submit
    assert rig.exec.starts == []  # nothing was written
    assert result.verdict is Verdict.DENY
    assert RuleId.KILL_STOPPED in {d.rule for d in result.decisions}
    assert (await rig.intents.get(result.intent.intent_id)).status is IntentStatus.CANCELLED


async def test_the_old_unfenced_claim_wrote_after_a_stop_when_the_redis_flag_was_gone(
    tmp_path: Path,
) -> None:
    """The hole the fence closes. A stop cancels the intents that exist *at that moment*; a
    submit that starts after it records a fresh PENDING intent. Only the Redis flag stopped it,
    and with the flag lost (outage, restart) the old claim, which only compared statuses, let it
    write. This test fails against the pre-fence claim: it is why the fence exists."""
    rig = Rig(tmp_path)

    def unfenced_claim(intent_id: str) -> tuple[Claim, str | None]:
        with rig.intents._connect() as conn:  # the old UPDATE, no fence check
            cur = conn.execute(
                "UPDATE intents SET status = 'EXECUTING' WHERE intent_id = ?"
                " AND status IN ('PENDING','FAILED')",
                (intent_id,),
            )
        return (Claim.CLAIMED if cur.rowcount == 1 else Claim.LOST), None

    rig.intents._claim = unfenced_claim  # type: ignore[method-assign]
    ack = await rig.stop()
    await rig.gateway.submit(proposal(), CTX)
    assert [s for s in rig.exec.starts if s > ack] != []  # a write started after the stop


async def test_a_write_already_executing_when_the_stop_lands_is_left_alone(tmp_path: Path) -> None:
    rig = Rig(tmp_path, delay=0.15)
    submit = asyncio.create_task(rig.gateway.submit(proposal(), CTX))
    await asyncio.sleep(0.05)  # the write is in flight (EXECUTING)
    assert len(rig.exec.starts) == 1
    await rig.stop()
    result = await submit
    assert result.intent.status is IntentStatus.EXECUTED  # in flight before the stop: it finishes
    assert len(rig.exec.starts) == 1


async def test_a_stop_before_the_submit_blocks_it_even_with_a_blind_flag(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    await rig.stop()
    result = await rig.gateway.submit(proposal(), CTX)
    assert rig.exec.starts == []
    assert result.verdict is Verdict.DENY
    assert RuleId.KILL_STOPPED in {d.rule for d in result.decisions}


async def test_the_fence_is_scoped_to_its_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    await rig.stop(run="run-other")
    result = await rig.gateway.submit(proposal(), CTX)
    assert result.result == {"comment_id": 1}
    await rig.stop(run=None)  # a global stop fences every run
    other = await rig.gateway.submit(proposal(body="second"), CTX)
    assert other.verdict is Verdict.DENY
    assert len(rig.exec.starts) == 1


async def test_revoke_also_fences(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    async def revoker() -> str:
        return "token dropped"

    rig.switch.revoker = revoker
    await rig.stop(KillLevel.REVOKE)
    result = await rig.gateway.submit(proposal(), CTX)
    assert rig.exec.starts == []
    assert RuleId.KILL_REVOKED in {d.rule for d in result.decisions}


async def test_pause_holds_the_write_and_resume_lets_it_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    await rig.stop(KillLevel.PAUSE)
    held = await rig.gateway.submit(proposal(), CTX)
    assert rig.exec.starts == []
    assert RuleId.KILL_PAUSED in {d.rule for d in held.decisions}
    assert (await rig.intents.get(held.intent.intent_id)).status is IntentStatus.PENDING  # held
    await rig.switch.resume(RUN)
    after = await rig.gateway.submit(proposal(), CTX)
    assert after.result == {"comment_id": 1}


async def test_a_cancelled_intent_stays_cancelled_after_resume(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    await rig.stop()
    first = await rig.gateway.submit(proposal(), CTX)
    await rig.switch.resume(RUN)
    again = await rig.gateway.submit(proposal(), CTX)  # same proposal, same intent: final
    assert rig.exec.starts == []
    assert again.intent.intent_id == first.intent.intent_id
    assert again.intent.status is IntentStatus.CANCELLED


async def test_an_unreadable_redis_flag_still_fences(tmp_path: Path) -> None:
    from bugaboo.kill.switch import KillFlagUnavailableError  # noqa: PLC0415

    rig = Rig(tmp_path)

    async def broken(state: KillState) -> None:
        raise KillFlagUnavailableError("redis down")

    rig.store.set = broken  # type: ignore[method-assign]
    result = await rig.switch.engage(KillLevel.STOP, RUN)
    assert result.flag_set is False
    blocked = await rig.gateway.submit(proposal(), CTX)
    assert rig.exec.starts == []
    assert blocked.verdict is Verdict.DENY


@pytest.mark.parametrize("seed", [7, 2026])
async def test_200_random_interleavings_never_write_after_the_stop_is_acknowledged(
    tmp_path: Path, seed: int
) -> None:
    """Stop and submits race with random delays. The invariant: every write that started did so
    before the stop was acknowledged; none after."""
    rng = random.Random(seed)  # noqa: S311 - test timing, not security
    violations = 0
    wrote = 0
    refused = 0
    for i in range(100):
        rig = Rig(tmp_path / f"r{seed}-{i}", delay=rng.choice([0.0, 0.002]))
        run = f"run-fuzz-{i}"

        async def submit(n: int, run: str = run, rig: Rig = rig) -> GatewayResult:
            await asyncio.sleep(rng.uniform(0, 0.006))
            return await rig.gateway.submit(proposal(run, f"body-{n}"), CTX)

        async def stop(run: str = run, rig: Rig = rig) -> int:
            await asyncio.sleep(rng.uniform(0, 0.006))
            return await rig.stop(run=run)

        *_, ack = await asyncio.gather(*(submit(n) for n in range(3)), stop())
        late = [s for s in rig.exec.starts if s > ack]
        violations += len(late)
        wrote += len(rig.exec.starts)
        refused += 3 - len(rig.exec.starts)
    assert violations == 0
    assert wrote > 0  # some writes won the race...
    assert refused > 0  # ...and some lost it: both orders were exercised


# ---- crash recovery: OUTCOME_UNKNOWN and reconcile ---------------------------------------------


def push_proposal(run: str = RUN) -> ActionProposal:
    return ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id=run,
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        branch="scenario/S1",
        diff="diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n",
        commit_message="fix\n\nBugaboo-Run: " + run,
    )


async def _stranded(tmp_path: Path, prop: ActionProposal) -> tuple[Gateway, SqliteIntentStore, str]:
    """An intent left EXECUTING by a process that died, then a new gateway on the same database."""
    first = SqliteIntentStore(tmp_path / "db.sqlite")
    intent = await first.record(prop)
    claim, _ = await first.claim_fenced(intent.intent_id)
    assert claim is Claim.CLAIMED  # EXECUTING... and the process dies here
    store = SqliteIntentStore(tmp_path / "db.sqlite")
    return Gateway(store, Recorder(itertools.count(1)), tmp_path / "t"), store, intent.intent_id  # type: ignore[arg-type]


async def test_a_push_that_never_landed_becomes_failed_and_retryable(tmp_path: Path) -> None:
    gw, store, iid = await _stranded(tmp_path, push_proposal())

    async def head_of(repo: str, pr: int) -> str:
        return HEAD  # unchanged: the push did not land

    gw.head_of = head_of
    out = await gw.reconcile()
    assert [i.status for i in out] == [IntentStatus.FAILED]
    assert await store.claim(iid) is True  # FAILED is claimable: a retry may now run


async def test_a_push_that_landed_is_recognised_by_its_trailer(tmp_path: Path) -> None:
    gw, _, _ = await _stranded(tmp_path, push_proposal())
    new_head = "d" * 40

    async def head_of(repo: str, pr: int) -> str:
        return new_head

    async def message_of(repo: str, sha: str) -> str | None:
        assert sha == new_head
        return f"fix: something\n\nBugaboo-Run: {RUN}"

    gw.head_of = head_of
    out = await gw.reconcile(message_of)
    assert out[0].status is IntentStatus.EXECUTED
    assert out[0].result == {"commit": new_head, "reconciled": True}


async def test_a_branch_moved_by_someone_else_lapses_the_intent(tmp_path: Path) -> None:
    gw, _, _ = await _stranded(tmp_path, push_proposal())

    async def head_of(repo: str, pr: int) -> str:
        return "e" * 40

    async def message_of(repo: str, sha: str) -> str | None:
        return "a human's commit"

    gw.head_of = head_of
    out = await gw.reconcile(message_of)
    assert out[0].status is IntentStatus.LAPSED


async def test_a_stranded_comment_is_retry_safe(tmp_path: Path) -> None:
    gw, _, _ = await _stranded(tmp_path, proposal())
    out = await gw.reconcile()
    assert out[0].status is IntentStatus.FAILED  # comments are idempotent re-writes


async def test_a_forge_error_leaves_the_outcome_unknown_and_unclaimable(tmp_path: Path) -> None:
    gw, store, iid = await _stranded(tmp_path, push_proposal())

    async def head_of(repo: str, pr: int) -> str:
        raise ForgeError("forge down")

    gw.head_of = head_of
    assert await gw.reconcile() == []
    assert (await store.get(iid)).status is IntentStatus.OUTCOME_UNKNOWN
    assert await store.claim(iid) is False  # never blindly repeated


async def test_a_push_with_no_forge_reader_cannot_be_reconciled(tmp_path: Path) -> None:
    gw, store, iid = await _stranded(tmp_path, push_proposal())
    assert gw.head_of is None
    assert await gw.reconcile() == []
    assert (await store.get(iid)).status is IntentStatus.OUTCOME_UNKNOWN
    with pytest.raises(ExecutionError):
        await gw._resolve_unknown(push_proposal(), None)


async def test_reconcile_with_nothing_stranded_does_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    assert await rig.gateway.reconcile() == []
