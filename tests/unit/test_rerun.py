"""Running a head again: reopen, `/bugaboo rerun`, `bb run --force`; and onboarding a repo."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.api.intake import Intake
from bugaboo.api.manual import ManualRun, open_manual_run
from bugaboo.api.rerun import Rerun, is_rerun_command
from bugaboo.api.store import NewRun, OpenResult, RunStatus, SqliteRunStore
from bugaboo.api.webhook import parse_pull_request, to_new_run
from bugaboo.config import load_settings
from bugaboo.forge.bootstrap import BootstrapError, Bootstrapper, Paths
from bugaboo.forge.client import PullRequest
from bugaboo.forge.onboard import onboard, parse_source

HEAD, BASE = "a" * 40, "b" * 40


def _new(*, rerun: bool = False, head: str = HEAD, repo: str = "bb-admin/workverse") -> NewRun:
    return NewRun(
        repo=repo,
        pr_number=2,
        head_sha=head,
        base_sha=BASE,
        head_ref="feature",
        base_ref="main",
        head_repo=repo,
        author="dev",
        action="reopened" if rerun else "opened",
        rerun=rerun,
    )


async def test_rerun_opens_a_new_attempt_only_after_the_last_run_finished(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    _, first = await store.open_run("d1", "pull_request", _new())
    assert first is not None
    again, same = await store.open_run("d2", "pull_request", _new(rerun=True))
    assert again is OpenResult.DUPLICATE_HEAD  # still queued: never doubled
    assert same is not None
    assert same.run_id == first.run_id
    await store.finish(first.run_id, "REFUSED_POLICY", "x")
    ordinary, _ = await store.open_run("d3", "pull_request", _new())
    assert ordinary is OpenResult.DUPLICATE_HEAD  # a plain duplicate event stays a duplicate
    created, second = await store.open_run("d4", "pull_request", _new(rerun=True))
    assert created is OpenResult.CREATED
    assert second is not None
    assert second.run_id != first.run_id
    assert (second.attempt, second.status) == (2, RunStatus.QUEUED)
    waiting, _ = await store.open_run("d5", "pull_request", _new(rerun=True))
    assert waiting is OpenResult.DUPLICATE_HEAD  # attempt 2 is queued now


async def test_legacy_unique_constraint_is_removed_and_rows_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    cols = (
        "run_id TEXT PRIMARY KEY, repo TEXT NOT NULL, pr_number INTEGER NOT NULL,"
        " head_sha TEXT NOT NULL, base_sha TEXT NOT NULL, head_ref TEXT NOT NULL,"
        " base_ref TEXT NOT NULL, head_repo TEXT NOT NULL, author TEXT NOT NULL,"
        " action TEXT NOT NULL, delivery_id TEXT NOT NULL, status TEXT NOT NULL,"
        " created_at TEXT NOT NULL, outcome TEXT, detail TEXT, finished_at TEXT,"
        " UNIQUE (repo, pr_number, head_sha)"
    )
    conn.executescript(f"CREATE TABLE runs ({cols});")
    conn.execute(
        "INSERT INTO runs VALUES ('run-old','r/x',2,?,?,'f','main','r/x','a','opened','d0',"
        "'FINISHED','2026-11-29T00:00:00+00:00','REFUSED_POLICY','why','2026-11-29T00:01:00+00:00')",
        (HEAD, BASE),
    )
    conn.commit()
    conn.close()
    store = SqliteRunStore(path)
    old = await store.get("run-old")
    assert old is not None
    assert old.attempt == 1
    assert (old.outcome, old.detail) == ("REFUSED_POLICY", "why")
    created, run = await store.open_run("d1", "pull_request", _new(rerun=True, repo="r/x"))
    assert created is OpenResult.CREATED
    assert run is not None
    assert run.attempt == 2


def _event(action: str) -> bytes:
    sha = {"sha": HEAD, "ref": "f", "repo": {"full_name": "o/r"}}
    return json.dumps(
        {
            "action": action,
            "repository": {"full_name": "o/r"},
            "pull_request": {
                "number": 2,
                "head": sha,
                "base": {**sha, "sha": BASE},
                "user": {"login": "dev"},
            },
        }
    ).encode()


def test_only_reopened_asks_for_a_rerun() -> None:
    assert to_new_run(parse_pull_request(_event("reopened"))).rerun is True
    assert to_new_run(parse_pull_request(_event("opened"))).rerun is False
    assert to_new_run(parse_pull_request(_event("synchronized"))).rerun is False


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("/bugaboo rerun", True),
        ("/bugaboo rerun   \nthanks", True),
        ("please /bugaboo rerun", False),
        ("/bugaboo rerun now", False),
        ("/bugaboo approve run-1", False),
    ],
)
def test_rerun_command_is_the_exact_first_line(text: str, ok: bool) -> None:
    assert is_rerun_command(text) is ok


class _Forge:
    def __init__(self, state: str = "open") -> None:
        self.state = state

    async def get_pull(self, repo: str, number: int) -> PullRequest:
        return PullRequest(
            number=number, title="t", body="b", author="dev", state=self.state,
            base_ref="main", base_sha=BASE, head_ref="f", head_sha=HEAD,
            head_repo=repo, base_repo=repo,
        )  # fmt: skip


def _comment(text: str = "/bugaboo rerun", sender: str = "maint") -> dict[str, Any]:
    return {
        "action": "created",
        "issue": {"number": 2},
        "is_pull": True,
        "comment": {"body": text},
        "sender": {"login": sender},
        "repository": {"full_name": "bb-admin/workverse"},
    }


async def _rerun(tmp_path: Path, *, can: bool = True, state: str = "open") -> tuple[Rerun, Any]:
    store = SqliteRunStore(tmp_path / "db.sqlite")

    class _Queue:
        async def enqueue(self, run_id: str) -> str:
            return "1-0"

    async def can_write(repo: str, user: str) -> bool:
        return can

    rerun = Rerun(_Forge(state), can_write, "bugaboo-bot")  # type: ignore[arg-type]
    rerun.intake = Intake("s", store, _Queue(), tmp_path)  # type: ignore[arg-type]
    return rerun, store


async def test_comment_rerun_needs_write_permission_an_open_pr_and_a_finished_run(
    tmp_path: Path,
) -> None:
    denied, _ = await _rerun(tmp_path / "a", can=False)
    assert (await denied.handle(_comment()))[1].reason == "no_write_permission"
    closed, _ = await _rerun(tmp_path / "b", state="closed")
    assert (await closed.handle(_comment()))[1].reason == "pr_not_open"
    ok, store = await _rerun(tmp_path / "c")
    assert (await ok.handle(_comment(sender="bugaboo-bot")))[1].reason == "own_comment"
    _, first = await store.open_run("d0", "pull_request", _new(repo="bb-admin/workverse"))
    assert first is not None
    busy = await ok.handle(_comment())
    assert busy[1].status == "duplicate_head"  # the run is still queued: not doubled
    await store.finish(first.run_id, "REFUSED_POLICY", "x")
    code, ack = await ok.handle(_comment())
    assert (code, ack.status) == (202, "queued")
    assert ack.run_id != first.run_id


async def test_manual_run_takes_a_repo_and_force(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")

    class _Queue:
        async def enqueue(self, run_id: str) -> str:
            return "1-0"

    intake = Intake("s", store, _Queue(), tmp_path)  # type: ignore[arg-type]
    cfg = load_settings()
    body = ManualRun(pr_number=2, repo="bb-admin/workverse")
    code, ack = await open_manual_run(body, cfg, _Forge(), intake)  # type: ignore[arg-type]
    assert code == 202
    run = await store.get(ack.run_id or "")
    assert run is not None
    assert run.repo == "bb-admin/workverse"
    await store.finish(run.run_id, "FIXED_PUSHED", "x")
    forced = ManualRun(pr_number=2, repo="bb-admin/workverse", force=True)
    _code2, ack2 = await open_manual_run(forced, cfg, _Forge(), intake)  # type: ignore[arg-type]
    assert ack2.status == "queued"
    assert ack2.run_id != ack.run_id


def test_parse_source() -> None:
    assert parse_source("https://github.com/Bhavesh-More/workVerse").default_name == "workverse"
    assert parse_source("Bhavesh-More/workVerse.git").clone_url.endswith("/workVerse.git")
    with pytest.raises(BootstrapError):
        parse_source("https://evil.example.com/a/b")
    with pytest.raises(BootstrapError):
        parse_source("not a repo")


def test_onboard_migrates_once_then_wires_collaborator_protection_and_webhook(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, str]] = []
    exists = {"repo": False}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        path = request.url.path
        if request.method == "GET" and path == "/api/v1/repos/bb-admin/demo":
            if exists["repo"]:
                return httpx.Response(200, json={"default_branch": "trunk"})
            return httpx.Response(404)
        if path == "/api/v1/repos/migrate":
            exists["repo"] = True
            return httpx.Response(201, json={"default_branch": "trunk"})
        if request.method == "GET" and "branch_protections" in path:
            return httpx.Response(404)
        if request.method == "GET" and path.endswith("/hooks"):
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={})

    settings = load_settings()
    client = httpx.Client(base_url="http://g", transport=httpx.MockTransport(handler))
    boot = Bootstrapper(settings, Paths(secrets_dir=tmp_path, seed_dir=tmp_path), client)
    src = parse_source("o/demo")
    assert onboard(boot, src, "demo") == "trunk"
    assert ("POST", "/api/v1/repos/migrate") in calls
    assert ("PUT", "/api/v1/repos/bb-admin/demo/collaborators/bugaboo-bot") in calls
    assert ("POST", "/api/v1/repos/bb-admin/demo/branch_protections") in calls
    assert ("POST", "/api/v1/repos/bb-admin/demo/hooks") in calls
    calls.clear()
    assert onboard(boot, src, "demo") == "trunk"
    assert ("POST", "/api/v1/repos/migrate") not in calls  # second run: already there
    with pytest.raises(BootstrapError):
        onboard(boot, src, "../bad")
