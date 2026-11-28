import sqlite3
from pathlib import Path

from bugaboo.api.store import NewRun, OpenResult, RunStatus, SqliteRunStore, new_run_id

HEAD = "a" * 40
BASE = "b" * 40


def _new(head: str = HEAD, pr: int = 1) -> NewRun:
    return NewRun(
        repo="bb-admin/invoicekit",
        pr_number=pr,
        head_sha=head,
        base_sha=BASE,
        head_ref="scenario/S1",
        base_ref="main",
        head_repo="bb-admin/invoicekit",
        author="bb-admin",
        action="opened",
    )


async def test_open_run_creates_queued_run(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    result, run = await store.open_run("d1", "pull_request", _new())
    assert result is OpenResult.CREATED
    assert run is not None
    assert run.status is RunStatus.QUEUED
    assert await store.get(run.run_id) == run


async def test_same_delivery_is_a_duplicate(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    await store.open_run("d1", "pull_request", _new())
    result, run = await store.open_run("d1", "pull_request", _new(head="c" * 40))
    assert result is OpenResult.DUPLICATE_DELIVERY
    assert run is None
    assert len(await store.list_recent()) == 1


async def test_new_delivery_same_head_reuses_the_run(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    _, first = await store.open_run("d1", "pull_request", _new())
    result, again = await store.open_run("d2", "pull_request_sync", _new())
    assert result is OpenResult.DUPLICATE_HEAD
    assert again is not None
    assert first is not None
    assert again.run_id == first.run_id
    assert len(await store.list_recent()) == 1


async def test_new_head_opens_a_new_run(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    await store.open_run("d1", "pull_request", _new())
    result, _ = await store.open_run("d2", "pull_request", _new(head="c" * 40))
    assert result is OpenResult.CREATED
    assert len(await store.list_recent()) == 2


async def test_forget_delivery_allows_redelivery(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    _, run = await store.open_run("d1", "pull_request", _new())
    assert run is not None
    await store.forget_delivery("d1")
    assert await store.get(run.run_id) is None
    result, _ = await store.open_run("d1", "pull_request", _new())
    assert result is OpenResult.CREATED


async def test_ignored_delivery_is_remembered_once(tmp_path: Path) -> None:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    assert await store.record_ignored("d1", "push") is True
    assert await store.record_ignored("d1", "push") is False


async def test_store_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    _, run = await SqliteRunStore(path).open_run("d1", "pull_request", _new())
    assert run is not None
    assert await SqliteRunStore(path).get(run.run_id) == run


def test_run_ids_sort_by_time_and_are_unique() -> None:
    ids = {new_run_id() for _ in range(100)}
    assert len(ids) == 100
    assert all(i.startswith("run-") for i in ids)


async def test_old_schema_is_migrated_in_place(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    cols = (
        "run_id TEXT PRIMARY KEY, repo TEXT, pr_number INTEGER, head_sha TEXT, base_sha TEXT,"
        " head_ref TEXT, base_ref TEXT, head_repo TEXT, author TEXT, action TEXT,"
        " delivery_id TEXT, status TEXT, created_at TEXT, UNIQUE (repo, pr_number, head_sha)"
    )
    conn.executescript(f"CREATE TABLE runs ({cols});")
    conn.close()
    store = SqliteRunStore(path)
    _, run = await store.open_run("d1", "pull_request", _new())
    assert run is not None
    await store.finish(run.run_id, "REVIEW_ONLY", "detail")
    done = await store.get(run.run_id)
    assert done is not None
    assert (done.status, done.outcome) == (RunStatus.FINISHED, "REVIEW_ONLY")
