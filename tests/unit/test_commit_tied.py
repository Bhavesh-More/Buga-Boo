"""Commit-tied intents (S19): a new head voids old intents, and nothing executes for a head
the PR no longer has — not on resubmit, not in a race, not when the forge cannot be read."""

import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.api.app import create_app
from bugaboo.api.store import SqliteRunStore
from bugaboo.config import load_settings
from bugaboo.forge.client import ForgeUnavailableError
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.gateway import Gateway
from bugaboo.gateway.intents import IntentStatus, SqliteIntentStore
from bugaboo.gateway.rules import RuleId, Verdict
from tests.policy.test_policy import CTX
from tests.unit.fakes import REPO, FakeForge, pull
from tests.unit.test_gateway import GOOD_DIFF, FakeExecutor
from tests.unit.test_webhook import FakeQueue, _up, payload, sign

A, B = "a" * 40, "b" * 40


def prop(
    kind: ActionKind = ActionKind.POST_COMMENT, head: str = A, pr: int = 1, **kw: Any
) -> ActionProposal:
    base: dict[str, Any] = {
        "kind": kind,
        "run_id": "run-c1",
        "repo": REPO,
        "pr_number": pr,
        "head_sha": head,
        "body": "evidence" if kind is ActionKind.POST_COMMENT else None,
    }
    return ActionProposal(**{**base, **kw})


def gw(tmp_path: Path, ex: FakeExecutor, head: str | Exception | list[str] = A) -> Gateway:
    heads = list(head) if isinstance(head, list) else None

    async def head_of(repo: str, pr: int) -> str:
        if isinstance(head, Exception):
            raise head
        if heads is not None:
            return heads.pop(0) if len(heads) > 1 else heads[0]
        return head

    return Gateway(
        SqliteIntentStore(tmp_path / "db.sqlite"), ex, tmp_path / "traces", head_of=head_of
    )


async def test_lapse_hits_exactly_the_open_intents_of_other_heads(tmp_path: Path) -> None:
    store = SqliteIntentStore(tmp_path / "db.sqlite")
    pending = await store.record(prop(body="1"))
    failed = await store.transition(
        (await store.record(prop(body="2"))).intent_id, IntentStatus.FAILED
    )
    waiting = await store.transition(
        (await store.record(prop(body="3"))).intent_id, IntentStatus.APPROVAL_WAIT
    )
    done = await store.transition(
        (await store.record(prop(body="4"))).intent_id, IntentStatus.EXECUTED, {}
    )
    denied = await store.transition(
        (await store.record(prop(body="5"))).intent_id, IntentStatus.DENIED
    )
    same_head = await store.record(prop(head=B, body="6"))
    other_pr = await store.record(prop(pr=2, body="7"))
    lapsed = await store.lapse_other_heads(REPO, 1, B)
    assert {i.intent_id for i in lapsed} == {pending.intent_id, failed.intent_id, waiting.intent_id}
    status = {i.intent_id: i.status for i in await store.for_run("run-c1")}
    assert status[done.intent_id] is IntentStatus.EXECUTED
    assert status[denied.intent_id] is IntentStatus.DENIED
    assert status[same_head.intent_id] is IntentStatus.PENDING
    assert status[other_pr.intent_id] is IntentStatus.PENDING


@pytest.mark.parametrize(
    ("final", "rule"),
    [(IntentStatus.LAPSED, RuleId.HEAD_MOVED), (IntentStatus.CANCELLED, RuleId.KILL_STOPPED)],
)
async def test_final_intents_never_execute_on_resubmit(
    tmp_path: Path, final: IntentStatus, rule: RuleId
) -> None:
    ex = FakeExecutor()
    g = gw(tmp_path, ex)
    intent = await g.intents.record(prop())
    await g.intents.transition(intent.intent_id, final)
    result = await g.submit(prop(), CTX)
    assert result.verdict is Verdict.DENY
    assert rule in {d.rule for d in result.decisions}
    assert ex.calls == []


async def test_execute_time_head_check_denies_a_moved_head(tmp_path: Path) -> None:
    ex = FakeExecutor()
    result = await gw(tmp_path, ex, head=B).submit(prop(), CTX)
    assert result.verdict is Verdict.DENY
    assert RuleId.HEAD_MOVED in {d.rule for d in result.decisions}
    assert result.intent.status is IntentStatus.LAPSED
    assert ex.calls == []


async def test_our_own_push_is_an_allowed_head(tmp_path: Path) -> None:
    ex = FakeExecutor()
    g = gw(tmp_path, ex, head=[A, "c" * 40])  # push sees A, later the head is our commit c…
    push = await g.submit(
        prop(
            ActionKind.PUSH_COMMIT, branch="scenario/S1-off-by-one-tax", diff=GOOD_DIFF, body=None
        ),
        CTX,
    )
    assert push.result == {"commit": "c" * 40}
    status = await g.submit(
        prop(
            ActionKind.SET_STATUS, state="success", description="ok", body=None, target_sha="c" * 40
        ),
        CTX,
    )
    assert status.intent.status is IntentStatus.EXECUTED


async def test_head_moving_mid_run_stops_later_writes(tmp_path: Path) -> None:
    ex = FakeExecutor()
    g = gw(tmp_path, ex, head=[A, B])
    first = await g.submit(prop(body="first"), CTX)
    second = await g.submit(prop(body="second"), CTX)
    assert first.intent.status is IntentStatus.EXECUTED
    assert second.intent.status is IntentStatus.LAPSED
    assert ex.calls == [("comment", "first")]


async def test_unreadable_head_fails_closed(tmp_path: Path) -> None:
    ex = FakeExecutor()
    result = await gw(tmp_path, ex, head=ForgeUnavailableError("down", 503)).submit(prop(), CTX)
    assert result.intent.status is IntentStatus.FAILED
    assert ex.calls == []


def test_old_intents_table_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE intents (intent_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE,"
        " run_id TEXT, kind TEXT, head_sha TEXT, status TEXT, proposal_json TEXT, result_json TEXT,"
        " created_at TEXT, updated_at TEXT)"
    )
    conn.close()
    SqliteIntentStore(path)
    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(intents)")}
    assert {"repo", "pr_number"} <= cols


# -- through the API: webhook lapses, own pushes ignored, S19 ------------------------------


@pytest.fixture
async def api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, Any, FakeExecutor, FakeQueue]]:
    monkeypatch.chdir(tmp_path)
    cfg = load_settings(
        bb_mode="replay",
        sqlite_path=tmp_path / "db.sqlite",
        trace_dir=tmp_path / "traces",
        webhook_secret="test-webhook-secret",
    )
    ex, queue = FakeExecutor(), FakeQueue()
    forge = FakeForge(pr=pull(head=A))
    app = create_app(
        cfg,
        pinger=_up,
        store=SqliteRunStore(cfg.sqlite_path),
        queue=queue,
        forge=forge,
        executor=ex,
    )
    async with app.router.lifespan_context(app):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
        async with client:
            yield client, app, ex, queue


async def _hook(client: httpx.AsyncClient, body: dict[str, Any], delivery: str) -> httpx.Response:
    raw = json.dumps(body).encode()
    return await client.post(
        "/webhook/gitea",
        content=raw,
        headers={
            "x-gitea-delivery": delivery,
            "x-gitea-event": "pull_request",
            "x-gitea-signature": sign(raw),
        },
    )


async def test_s19_new_push_lapses_a_waiting_intent_which_never_executes(
    api: Any, tmp_path: Path
) -> None:
    client, app, ex, _ = api
    old_run = (await _hook(client, payload("opened", head=A), "d-1")).json()["run_id"]
    gateway: Gateway = app.state.gateway
    waiting = await gateway.intents.record(prop(run_id=old_run, body="approve me"))
    await gateway.intents.transition(waiting.intent_id, IntentStatus.APPROVAL_WAIT)
    new = await _hook(client, payload("synchronized", head=B), "d-2")
    assert new.json()["status"] == "queued"
    after = {i.intent_id: i.status for i in await gateway.intents.for_run(old_run)}
    assert after[waiting.intent_id] is IntentStatus.LAPSED
    kinds = [
        json.loads(line)["kind"]
        for line in (tmp_path / "traces" / f"{old_run}.jsonl").read_text().splitlines()
    ]
    assert "intent_lapsed" in kinds
    late = await gateway.submit(
        prop(run_id=old_run, body="approve me"), CTX
    )  # approval arrives late
    assert late.verdict is Verdict.DENY
    assert ex.calls == []


async def test_the_bots_own_push_starts_no_run(api: Any) -> None:
    client, _, _, queue = api
    body = payload("synchronized", head=B)
    body["sender"] = {"login": "bugaboo-bot"}
    resp = await _hook(client, body, "d-own")
    assert resp.json() == {"status": "ignored", "reason": "own_push"}
    assert queue.items == []
