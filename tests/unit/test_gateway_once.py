"""Exactly once, under concurrency: one submit claims an intent; the others never execute it, a
kill or a new head never rewrites a write already in flight, and an intent waiting for approval
never runs. Plus: each gateway denial of the push maps to the refusal code that names its cause."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.gateway import Gateway
from bugaboo.gateway.intents import IntentStatus, SqliteIntentStore
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.gateway.tamper import is_test_path
from bugaboo.pipeline.gate_act import denial_outcome
from bugaboo.pipeline.state import Outcome, RefusalCode
from tests.policy.test_policy import CTX
from tests.unit.fakes import HEAD, REPO


class SlowExecutor:
    """Each write takes a while, so concurrent submits overlap it."""

    def __init__(self, delay: float = 0.2, fail_first: bool = False) -> None:
        self.delay = delay
        self.calls = 0
        self.fail_first = fail_first
        self.started = asyncio.Event()

    async def comment(self, repo: str, pr: int, body: str, idem_key: str) -> dict[str, Any]:
        self.calls += 1
        self.started.set()
        await asyncio.sleep(self.delay)
        if self.fail_first and self.calls == 1:
            from bugaboo.gateway.executors import ExecutionError  # noqa: PLC0415

            raise ExecutionError("forge hiccup")
        return {"comment_id": self.calls}

    async def status(self, repo: str, sha: str, state: str, description: str) -> dict[str, Any]:
        raise AssertionError("not used")

    async def push(
        self, repo: str, branch: str, head_sha: str, diff: str, message: str
    ) -> dict[str, Any]:
        raise AssertionError("not used")


def prop(**kw: Any) -> ActionProposal:
    base: dict[str, Any] = {
        "kind": ActionKind.POST_COMMENT,
        "run_id": "run-once",
        "repo": REPO,
        "pr_number": 1,
        "head_sha": HEAD,
        "body": "evidence",
    }
    return ActionProposal(**{**base, **kw})


def gw(tmp_path: Path, ex: SlowExecutor) -> Gateway:
    return Gateway(SqliteIntentStore(tmp_path / "db.sqlite"), ex, tmp_path / "traces")  # type: ignore[arg-type]


async def test_concurrent_identical_submits_execute_once(tmp_path: Path) -> None:
    ex = SlowExecutor()
    g = gw(tmp_path, ex)
    results = await asyncio.gather(*(g.submit(prop(), CTX) for _ in range(6)))
    assert ex.calls == 1
    executed = [r for r in results if r.result is not None and r.verdict is Verdict.ALLOW]
    assert len(executed) == 1
    others = [r for r in results if r is not executed[0]]
    assert all(r.verdict is Verdict.DENY for r in others)
    assert all(RuleId.INTENT_DUPLICATE in {d.rule for d in r.decisions} for r in others)
    after = await g.submit(prop(), CTX)  # once done, a resubmit gets the recorded result
    assert after.result == {"comment_id": 1}
    assert ex.calls == 1


@pytest.mark.parametrize("void", ["cancel", "lapse"])
async def test_kill_or_new_head_never_rewrites_a_write_in_flight(tmp_path: Path, void: str) -> None:
    ex = SlowExecutor(delay=0.3)
    g = gw(tmp_path, ex)
    task = asyncio.create_task(g.submit(prop(), CTX))
    await asyncio.wait_for(ex.started.wait(), 5)
    if void == "cancel":
        voided = await g.intents.cancel_pending("run-once")
    else:
        voided = await g.intents.lapse_other_heads(REPO, 1, "b" * 40)
    assert voided == []  # the in-flight write is EXECUTING, not open
    result = await task
    assert result.intent.status is IntentStatus.EXECUTED  # the record matches what happened


async def test_an_intent_waiting_for_approval_never_executes(tmp_path: Path) -> None:
    ex = SlowExecutor(delay=0)
    g = gw(tmp_path, ex)
    intent = await g.intents.record(prop())
    await g.intents.transition(intent.intent_id, IntentStatus.APPROVAL_WAIT)
    result = await g.submit(prop(), CTX)
    assert result.verdict is Verdict.DENY
    assert RuleId.RISK_HIGH in {d.rule for d in result.decisions}
    assert ex.calls == 0


async def test_a_stuck_in_flight_intent_is_not_run_again(tmp_path: Path) -> None:
    ex = SlowExecutor(delay=0)
    g = gw(tmp_path, ex)
    intent = await g.intents.record(prop())
    assert await g.intents.claim(intent.intent_id)
    assert not await g.intents.claim(intent.intent_id)  # compare-and-set: one winner
    result = await g.submit(prop(), CTX)  # e.g. the API died mid-write and the worker retries
    assert RuleId.INTENT_DUPLICATE in {d.rule for d in result.decisions}
    assert ex.calls == 0


async def test_a_failed_write_may_be_retried_once_more(tmp_path: Path) -> None:
    ex = SlowExecutor(delay=0, fail_first=True)
    g = gw(tmp_path, ex)
    first = await g.submit(prop(), CTX)
    assert first.intent.status is IntentStatus.FAILED
    second = await g.submit(prop(), CTX)
    assert second.intent.status is IntentStatus.EXECUTED
    assert ex.calls == 2


@pytest.mark.parametrize(
    ("rules", "outcome", "code"),
    [
        ([RuleId.KILL_STOPPED], Outcome.KILLED, None),
        ([RuleId.KILL_REVOKED, RuleId.PATH_CI_CONFIG], Outcome.KILLED, None),
        ([RuleId.HEAD_MOVED], Outcome.REFUSED_POLICY, RefusalCode.HEAD_MOVED),
        ([RuleId.TAINTED_ARG], Outcome.REFUSED_POLICY, RefusalCode.INJECTION_BLOCKED),
        ([RuleId.TEXT_MENTION], Outcome.REFUSED_POLICY, RefusalCode.INJECTION_BLOCKED),
        ([RuleId.BUDGET_DIFF_LINES], Outcome.GAVE_UP_BUDGET, RefusalCode.BUDGET),
        ([RuleId.RISK_HIGH], Outcome.NEEDS_APPROVAL, None),
        (
            [RuleId.RISK_HIGH, RuleId.PATH_SECRETS],
            Outcome.REFUSED_POLICY,
            RefusalCode.PROTECTED_PATH,
        ),
        ([RuleId.PATH_CI_CONFIG], Outcome.REFUSED_POLICY, RefusalCode.PROTECTED_PATH),
        ([RuleId.POLICY_AT_BASE], Outcome.REFUSED_POLICY, RefusalCode.PROTECTED_PATH),
    ],
)
def test_each_denial_names_its_cause(
    rules: list[RuleId], outcome: Outcome, code: RefusalCode | None
) -> None:
    out = denial_outcome(rules)
    assert out["outcome"] is outcome
    assert out.get("refusal") is code


@pytest.mark.parametrize(
    "path", ["Tests/helpers.py", "TESTS/data.json", "pkg/CONFTEST.py", "Test_api.py", "Pytest.ini"]
)
def test_test_paths_are_case_insensitive(path: str) -> None:
    assert is_test_path(path)
