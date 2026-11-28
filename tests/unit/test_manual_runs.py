"""``POST /runs`` (manual trigger) and ``GET /runs/{id}/trace``."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from bugaboo.api.app import create_app
from bugaboo.api.store import SqliteRunStore
from bugaboo.config import load_settings
from tests.unit.fakes import FakeForge, pull
from tests.unit.test_webhook import FakeQueue, _up


@pytest.fixture
async def api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, FakeQueue, FakeForge]]:
    monkeypatch.chdir(tmp_path)
    cfg = load_settings(
        bb_mode="replay", sqlite_path=tmp_path / "db.sqlite", trace_dir=tmp_path / "traces"
    )
    queue, forge = FakeQueue(), FakeForge()
    app = create_app(
        cfg, pinger=_up, store=SqliteRunStore(cfg.sqlite_path), queue=queue, forge=forge
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            yield client, queue, forge


async def test_manual_run_by_pr_is_queued_and_traced(
    api: tuple[httpx.AsyncClient, FakeQueue, FakeForge],
) -> None:
    client, queue, _ = api
    resp = await client.post("/runs", json={"pr_number": 1})
    assert resp.status_code == 202
    run_id = resp.json()["run_id"]
    assert queue.items == [run_id]
    run = (await client.get(f"/runs/{run_id}")).json()
    assert run["action"] == "manual"
    trace = (await client.get(f"/runs/{run_id}/trace")).json()
    assert trace["chain_ok"] is True
    assert [e["kind"] for e in trace["events"]] == ["run_opened", "run_queued"]


async def test_manual_run_for_same_head_reuses_the_run(
    api: tuple[httpx.AsyncClient, FakeQueue, FakeForge],
) -> None:
    client, queue, _ = api
    first = (await client.post("/runs", json={"pr_number": 1})).json()["run_id"]
    again = await client.post("/runs", json={"pr_number": 1})
    assert again.status_code == 200
    assert again.json() == {"status": "duplicate_head", "run_id": first}
    assert len(queue.items) == 1


async def test_scenario_resolves_to_its_open_pr(
    api: tuple[httpx.AsyncClient, FakeQueue, FakeForge],
) -> None:
    client, _, _ = api
    resp = await client.post("/runs", json={"scenario": "S1"})
    assert resp.status_code == 202
    missing = await client.post("/runs", json={"scenario": "S99"})
    assert (missing.status_code, missing.json()["reason"]) == (404, "pr_not_found")


async def test_closed_or_missing_pr_is_refused(
    api: tuple[httpx.AsyncClient, FakeQueue, FakeForge],
) -> None:
    client, queue, forge = api
    assert (await client.post("/runs", json={"pr_number": 42})).status_code == 404
    forge.pr = pull(state="closed")
    assert (await client.post("/runs", json={"pr_number": 1})).status_code == 409
    assert queue.items == []


@pytest.mark.parametrize(
    "body", [{}, {"pr_number": 1, "scenario": "S1"}, {"scenario": "../x"}, {"pr_number": 0}]
)
async def test_invalid_bodies_are_422(
    api: tuple[httpx.AsyncClient, FakeQueue, FakeForge], body: dict[str, object]
) -> None:
    assert (await api[0].post("/runs", json=body)).status_code == 422


@pytest.mark.parametrize("run_id", ["run-nope", "../../etc/passwd", "x"])
async def test_trace_for_unknown_or_bad_id_is_404(
    api: tuple[httpx.AsyncClient, FakeQueue, FakeForge], run_id: str
) -> None:
    assert (await api[0].get(f"/runs/{run_id}/trace")).status_code == 404
