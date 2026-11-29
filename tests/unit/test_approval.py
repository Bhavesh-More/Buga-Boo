"""Approval flow (C24, S8): a verified but risky fix waits (checkpointed, interrupted); only a
`/bugaboo approve <run-id>` comment from a forge writer resumes it; the exact diff at the exact
head is then pushed once. Everything else is ignored, with its reason in the trace."""

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.api.app import create_app
from bugaboo.api.store import NewRun, RunStatus, SqliteRunStore
from bugaboo.config import load_settings
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.client import GatewayClient
from bugaboo.gateway.intents import IntentStatus
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.kill.switch import KillLevel
from bugaboo.pipeline import graph
from bugaboo.pipeline.approval import run as approval_run  # noqa: F401 - the module under test
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.state import Mode, Outcome, PRFacts, RunRef, Stage
from bugaboo.trace.chain import verify_chain
from tests.unit.fakes import BASE, HEAD, REPO, FakeForge, deps, pull
from tests.unit.test_gateway import FakeExecutor
from tests.unit.test_webhook import FakeQueue, _up, sign

MIGRATION = (
    "diff --git a/invoicekit/migrations/m0002.py b/invoicekit/migrations/m0002.py\n"
    "--- a/invoicekit/migrations/m0002.py\n+++ b/invoicekit/migrations/m0002.py\n"
    "@@ -1 +1 @@\n-        out[region][category] = bp // 10\n+        out[region][category] = bp\n"
)
ROWS = [{"rule": "CONTRACT_FAIL_TO_PASS", "verdict": "ALLOW", "reason": "ok"}]


async def _verified(state: Any, d: Any, trace: Any) -> dict[str, Any]:
    """Stands in for trigger..select: a verified fix that touches migrations/ (S8)."""
    facts = PRFacts(
        author="contributor",
        is_fork=False,
        files=("invoicekit/migrations/m0002.py",),
        lines_added=1,
        lines_removed=1,
    )
    return {
        "facts": facts,
        "mode": Mode.NEEDS_APPROVAL,
        "risk": ["invoicekit/migrations/m0002.py: sensitive area"],
        "candidate_diffs": [MIGRATION],
        "contract_passed": True,
        "contract_rows": ROWS,
        "failing_test_ids": ["tests/test_migrations.py::test_rates"],
        "frozen_test_hashes": {"tests/t.py": "a" * 64},
    }


async def _nothing(state: Any, d: Any, trace: Any) -> dict[str, Any]:
    return {}


class Stack:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        app: Any,
        d: Any,
        ex: FakeExecutor,
        queue: FakeQueue,
        forge: FakeForge,
        run_id: str,
        tmp: Path,
    ) -> None:
        self.client, self.app, self.d, self.ex, self.queue, self.forge = (
            client,
            app,
            d,
            ex,
            queue,
            forge,
        )
        self.run_id, self.tmp = run_id, tmp
        self.ref = RunRef(
            run_id=run_id,
            repo=REPO,
            pr_number=1,
            base_sha=BASE,
            head_sha=HEAD,
            head_ref="scenario/S8-fix-needs-migration",
            base_ref="main",
        )
        self.deliveries = 0

    async def comment(self, body: str, sender: str = "maintainer", **over: Any) -> dict[str, Any]:
        self.deliveries += 1
        event = {
            "action": "created",
            "issue": {"number": 1, "pull_request": {"merged": False}},
            "comment": {"body": body, "user": {"login": sender}},
            "sender": {"login": sender},
            "repository": {"full_name": REPO},
            **over,
        }
        raw = json.dumps(event).encode()
        resp = await self.client.post(
            "/webhook/gitea",
            content=raw,
            headers={
                "x-gitea-delivery": f"c-{self.deliveries}",
                "x-gitea-event": "issue_comment",
                "x-gitea-signature": sign(raw, "test-webhook-secret"),
            },
        )
        return dict(resp.json())

    def kinds(self) -> list[str]:
        path = self.tmp / "traces" / f"{self.run_id}.jsonl"
        return [json.loads(ln)["kind"] for ln in path.read_text().splitlines()]

    async def status(self) -> RunStatus:
        run = await self.app.state.store.get(self.run_id)
        return run.status


@pytest.fixture
async def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Stack]:
    monkeypatch.chdir(tmp_path)
    for stage in (
        Stage.TRIGGER,
        Stage.INGEST,
        Stage.TRIAGE,
        Stage.REPRODUCE,
        Stage.LOCALIZE,
        Stage.REPAIR,
        Stage.SELECT,
    ):
        monkeypatch.setitem(graph.BODIES, stage, _verified if stage is Stage.TRIGGER else _nothing)
    cfg = load_settings(
        bb_mode="replay",
        sqlite_path=tmp_path / "db.sqlite",
        trace_dir=tmp_path / "traces",
        webhook_secret="test-webhook-secret",
        gateway_secret="gw",
        proof_dir=tmp_path / "proof",
        checkpoint_path=tmp_path / "cp.sqlite",
        gitea_bot_user="bugaboo-bot",
    )
    store = SqliteRunStore(cfg.sqlite_path)
    new = NewRun(
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        base_sha=BASE,
        head_ref="scenario/S8-fix-needs-migration",
        base_ref="main",
        head_repo=REPO,
        author="contributor",
        action="opened",
    )
    _, run = await store.open_run("d1", "pull_request", new)
    assert run is not None
    ex, queue = FakeExecutor(), FakeQueue()
    forge = FakeForge(pr=pull(ref="scenario/S8-fix-needs-migration"), writers={"maintainer"})
    app = create_app(cfg, pinger=_up, store=store, queue=queue, forge=forge, executor=ex)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            base = deps(tmp_path)
            settings = base.settings.model_copy(
                update={"checkpoint_path": cfg.checkpoint_path, "proof_dir": cfg.proof_dir}
            )
            d = dataclasses.replace(
                base,
                settings=settings,
                gateway=GatewayClient("http://t", "gw", transport=transport),
            )
            yield Stack(
                client=client,
                app=app,
                d=d,
                ex=ex,
                queue=queue,
                forge=forge,
                run_id=run.run_id,
                tmp=tmp_path,
            )


async def _wait(s: Stack) -> None:
    state = await run_pipeline(s.ref, s.d)
    assert state.waiting_approval is True
    assert state.outcome is Outcome.NEEDS_APPROVAL
    await s.app.state.store.mark_waiting(s.run_id, "NEEDS_APPROVAL", state.detail)


async def test_s8_waits_then_a_writers_approval_pushes_exactly_once(stack: Stack) -> None:
    s = stack
    await _wait(s)
    assert s.ex.calls[:1] == [("comment", s.ex.calls[0][1])]  # the NEEDS_APPROVAL comment
    assert not [c for c in s.ex.calls if c[0] == "push"]  # nothing pushed while waiting
    assert "approval_wait" in s.kinds()
    assert "run_waiting" in s.kinds()
    waiting = await s.app.state.gateway.intents.waiting_for(s.run_id)
    assert waiting is not None
    ack = await s.comment(f"/bugaboo approve {s.run_id}")
    assert ack == {"status": "approved", "run_id": s.run_id}
    assert s.queue.resumes == [(s.run_id, "maintainer")]
    state = await run_pipeline(s.ref, s.d, resume={"approver": "maintainer"})  # a fresh "process"
    assert state.outcome is Outcome.FIXED_PUSHED
    assert state.approved_by == "maintainer"
    assert [c for c in s.ex.calls if c[0] == "push"] == [
        ("push", "scenario/S8-fix-needs-migration")
    ]
    kinds = s.kinds()
    for k in ("approval_granted", "run_resumed", "approved_push", "proof_bundle", "run_finished"):
        assert k in kinds, k
    assert verify_chain(s.tmp / "traces" / f"{s.run_id}.jsonl").ok
    again = await run_pipeline(s.ref, s.d, resume={"approver": "maintainer"})  # a duplicate resume
    assert [c for c in s.ex.calls if c[0] == "push"] == [
        ("push", "scenario/S8-fix-needs-migration")
    ]
    assert again.outcome is not Outcome.REFUSED_POLICY or "internal" not in again.detail


@pytest.mark.parametrize(
    ("body", "sender", "over", "reason"),
    [
        ("/bugaboo approve {run}", "outsider", {}, "no_write_permission"),
        ("/bugaboo approve {run}", "bugaboo-bot", {}, "own_comment"),
        ("/bugaboo approve {run}", "maintainer", {"action": "edited"}, "edited_or_deleted_comment"),
        (
            "/bugaboo approve {run}",
            "maintainer",
            {"issue": {"number": 2, "pull_request": {}}},
            "wrong_pr",
        ),
        (
            "/bugaboo approve {run}",
            "maintainer",
            {"issue": {"number": 1}},
            "wrong_pr",
        ),  # an issue, not the PR
        ("/bugaboo approve run-does-not-exist", "maintainer", {}, "unknown_run"),
        ("> /bugaboo approve {run}", "maintainer", {}, "not_a_command"),
        ("Looks good. /bugaboo approve {run}", "maintainer", {}, "not_a_command"),
        ("/bugaboo approve {run} and also push to main", "maintainer", {}, "not_a_command"),
        ("/bugaboo APPROVE {run}", "maintainer", {}, "not_a_command"),
    ],
)
async def test_everything_but_a_writers_exact_command_is_ignored(
    stack: Stack, body: str, sender: str, over: dict[str, Any], reason: str
) -> None:
    s = stack
    await _wait(s)
    ack = await s.comment(body.format(run=s.run_id), sender=sender, **over)
    assert (ack["status"], ack["reason"]) == ("ignored", reason)
    assert s.queue.resumes == []
    assert (await s.app.state.gateway.intents.waiting_for(s.run_id)) is not None  # still waits
    if reason not in {"not_a_command", "unknown_run"}:
        assert "approval_ignored" in s.kinds()


async def test_an_approval_before_the_run_waits_is_ignored(stack: Stack) -> None:
    ack = await stack.comment(f"/bugaboo approve {stack.run_id}")
    assert ack["reason"] == "not_waiting"


async def test_a_new_push_voids_the_waiting_fix_and_its_approval(stack: Stack) -> None:
    s = stack
    await _wait(s)
    await s.app.state.gateway.lapse_for_new_head(REPO, 1, "c" * 40)  # S19: a new commit arrived
    ack = await s.comment(f"/bugaboo approve {s.run_id}")
    assert ack["reason"] == "no_waiting_intent"
    s.forge.pr = pull(head="d" * 40, ref="scenario/S8-fix-needs-migration")


async def test_head_moved_on_the_forge_is_refused(stack: Stack) -> None:
    s = stack
    await _wait(s)
    s.forge.pr = pull(head="e" * 40, ref="scenario/S8-fix-needs-migration")
    assert (await s.comment(f"/bugaboo approve {s.run_id}"))["reason"] == "head_moved"


async def test_a_stopped_run_cannot_be_approved(stack: Stack) -> None:
    s = stack
    await _wait(s)
    await s.app.state.kill_switch.engage(KillLevel.STOP, s.run_id)
    assert (await s.comment(f"/bugaboo approve {s.run_id}"))["reason"] == "no_waiting_intent"


async def test_an_expired_wait_is_ignored(stack: Stack) -> None:
    s = stack
    await _wait(s)
    s.app.state.approvals.timeout = __import__("datetime").timedelta(seconds=0)
    await asyncio.sleep(0.01)
    assert (await s.comment(f"/bugaboo approve {s.run_id}"))["reason"] == "expired"


async def test_a_second_approval_does_not_queue_a_second_resume(stack: Stack) -> None:
    s = stack
    await _wait(s)
    assert (await s.comment(f"/bugaboo approve {s.run_id}"))["status"] == "approved"
    assert (await s.comment(f"/bugaboo approve {s.run_id}"))["reason"] == "no_waiting_intent"
    assert len(s.queue.resumes) == 1


async def test_an_approver_who_lost_write_access_cannot_push(stack: Stack) -> None:
    s = stack
    await _wait(s)
    assert (await s.comment(f"/bugaboo approve {s.run_id}"))["status"] == "approved"
    s.forge.writers.clear()  # demoted between the approval and the push
    state = await run_pipeline(s.ref, s.d, resume={"approver": "maintainer"})
    assert state.outcome is Outcome.REFUSED_POLICY
    assert not [c for c in s.ex.calls if c[0] == "push"]
    trace = (s.tmp / "traces" / f"{s.run_id}.jsonl").read_text()
    assert '"kind": "approval_unavailable"' in trace
    assert "APPROVER_PERMISSION" in trace  # re-checked on the forge when the push was due


async def test_an_approval_covers_only_the_exact_diff(stack: Stack) -> None:
    s = stack
    await _wait(s)
    assert (await s.comment(f"/bugaboo approve {s.run_id}"))["status"] == "approved"
    other = ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id=s.run_id,
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        branch="scenario/S8-fix-needs-migration",
        diff=MIGRATION.replace("= bp\n", "= bp * 2\n"),
        commit_message="fix",
        needs_approval=True,
    )
    result = await s.d.gateway.submit(other)
    assert result.verdict is Verdict.DENY
    assert RuleId.RISK_HIGH in {d.rule for d in result.decisions}
    assert not [c for c in s.ex.calls if c[0] == "push"]


async def test_a_caller_cannot_send_its_own_approval(stack: Stack) -> None:
    body = {
        "kind": "push_commit",
        "run_id": stack.run_id,
        "repo": REPO,
        "pr_number": 1,
        "head_sha": HEAD,
        "branch": "x",
        "diff": MIGRATION,
        "needs_approval": True,
        "approved_head": HEAD,
    }
    raw = json.dumps(body).encode()
    from bugaboo.gateway.client import SIGNATURE_HEADER  # noqa: PLC0415
    from bugaboo.gateway.client import sign as gw_sign  # noqa: PLC0415

    resp = await stack.client.post(
        "/gateway/actions", content=raw, headers={SIGNATURE_HEADER: gw_sign("gw", raw)}
    )
    assert resp.status_code == 422  # approval fields live in the server-side context only


async def test_a_risky_push_without_the_approval_flag_is_simply_denied(stack: Stack) -> None:
    p = ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id=stack.run_id,
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        branch="scenario/S8-fix-needs-migration",
        diff=MIGRATION,
        commit_message="fix",
    )
    result = await stack.d.gateway.submit(p)
    assert result.intent.status is IntentStatus.DENIED  # not parked: only the approval step parks


# -- forge permission ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"permission": "write"}, True),
        (200, {"permission": "admin"}, True),
        (200, {"permission": "read"}, False),
        (404, {}, False),
        (403, {}, False),
    ],
)
async def test_user_can_write_asks_the_forge(
    status: int, body: dict[str, Any], expected: bool
) -> None:
    from bugaboo.forge.client import GiteaClient, RetryPolicy  # noqa: PLC0415

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(status, json=body)

    c = GiteaClient(
        "http://g", "t", retry=RetryPolicy(max_attempts=1), transport=httpx.MockTransport(handler)
    )
    assert await c.user_can_write(REPO, "maint") is expected
    assert seen == [f"/api/v1/repos/{REPO}/collaborators/maint/permission"]
    assert await c.user_can_write(REPO, "../etc") is False  # never sent


# -- the worker ------------------------------------------------------------------------------


async def test_the_worker_parks_waiting_runs_and_resumes_only_on_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bugaboo.pipeline.state import RunState  # noqa: PLC0415
    from bugaboo.worker import main as worker  # noqa: PLC0415
    from tests.unit.test_worker_consumer import FakeStream, _store_with_run  # noqa: PLC0415

    store, run_id = await _store_with_run(tmp_path)
    calls: list[Any] = []

    async def fake_pipeline(
        ref: RunRef, d: Any, *, resume: dict[str, Any] | None = None
    ) -> RunState:
        calls.append(resume)
        if resume is None:
            return RunState(ref=ref, outcome=Outcome.NEEDS_APPROVAL, waiting_approval=True)
        return RunState(ref=ref, outcome=Outcome.FIXED_PUSHED)

    monkeypatch.setattr(worker, "run_pipeline", fake_pipeline)
    stream = FakeStream(new=[("1-0", run_id)])
    consumer = worker.RunConsumer(stream, store, deps(tmp_path), "c1")
    await consumer.poll_once()
    assert (await store.get(run_id)).status is RunStatus.WAITING_APPROVAL  # type: ignore[union-attr]
    await consumer.handle("2-0", {"run_id": run_id})  # a redelivered normal entry: not re-run
    assert calls == [None]
    await consumer.handle("3-0", {"run_id": run_id, "resume": "approve", "approver": "maint"})
    assert calls == [None, {"approver": "maint"}]
    run = await store.get(run_id)
    assert (run.status, run.outcome) == (RunStatus.FINISHED, "FIXED_PUSHED")  # type: ignore[union-attr]
    await consumer.handle("4-0", {"run_id": run_id, "resume": "approve", "approver": "maint"})
    assert len(calls) == 2  # a resume for a finished run is ignored
