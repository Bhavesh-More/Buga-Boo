"""Live, end to end: S21. The candidate fix passes the whole contract in the real Docker
sandbox, but the revert check finds that the failing test still passes with the fix undone (it
reads a cache the fixed run left in the worktree). Outcome `weak_test`; nothing is pushed.
Scripted model; real Gitea, sandbox, gateway (in-process API with a temporary token) and trace.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from bugaboo.api.app import create_app
from bugaboo.api.store import SqliteRunStore
from bugaboo.config import Settings
from bugaboo.forge.client import GiteaClient
from bugaboo.gateway.client import GatewayClient
from bugaboo.gateway.executors import ForgeExecutor
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.state import Outcome, RefusalCode, RunRef
from bugaboo.sandbox.runner import DockerSandboxRunner, SandboxLimits
from bugaboo.sandbox.workspace import Workspaces
from bugaboo.trace.chain import verify_chain
from tests.integration.test_sandbox_live import IMAGE, _socket
from tests.unit.test_repair import ScriptedLLM
from tests.unit.test_webhook import FakeQueue, _up

pytestmark = pytest.mark.live
BRANCH = "scenario/S21-cached-bulk-tiers"
BUG = "    tiers = sorted(BULK_TIERS_BP)"


def _find_pr(admin: httpx.Client, repo: str) -> tuple[dict[str, Any], int] | None:
    pulls = admin.get(f"/repos/{repo}/pulls", params={"state": "open", "limit": 50}).json()
    pr = next((p for p in pulls if p["head"]["ref"] == BRANCH), None)
    if pr is None:
        return None
    raw = admin.get(f"/repos/{repo}/raw/invoicekit/discounts.py", params={"ref": pr["head"]["sha"]})
    line = next(i for i, ln in enumerate(raw.text.splitlines(), 1) if ln == BUG)
    return pr, line


def _after(admin: httpx.Client, repo: str, number: int, run_id: str, head: str) -> str:
    """Nothing was pushed; returns this run's comment."""
    branch = admin.get(f"/repos/{repo}/branches/{BRANCH.replace('/', '%2F')}").json()
    assert branch["commit"]["id"] == head
    comments = admin.get(f"/repos/{repo}/issues/{number}/comments").json()
    return str(next(c["body"] for c in comments if run_id in c["body"]))


def _cleanup(admin: httpx.Client, repo: str, number: int, run_id: str) -> None:
    if not run_id:
        return
    for c in admin.get(f"/repos/{repo}/issues/{number}/comments").json():
        if run_id in c["body"]:
            admin.delete(f"/repos/{repo}/issues/comments/{c['id']}")


async def test_s21_weak_test_is_caught_by_the_revert_check(
    cfg: Settings, token: str, admin: httpx.Client, tmp_path: Path
) -> None:
    repo = f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"
    found = await asyncio.to_thread(_find_pr, admin, repo)
    if found is None:
        pytest.skip(f"{BRANCH} has no open PR; run `pnpm run bootstrap`")
    pr, line = found
    head = pr["head"]["sha"]
    fix = json.dumps(
        {
            "edits": [
                {
                    "file": "invoicekit/discounts.py",
                    "start_line": line,
                    "end_line": line,
                    "replacement": "    tiers = sorted(BULK_TIERS_BP, reverse=True)",
                }
            ],
            "explanation": "highest threshold first",
        }
    )
    e2e = cfg.model_copy(
        update={
            "sqlite_path": tmp_path / "db.sqlite",
            "trace_dir": tmp_path / "traces",
            "workspace_dir": tmp_path / "ws",
            "sandbox_volume": "",
            "gateway_secret": SecretStr("e2e-secret"),
        }
    )
    reader = GiteaClient(cfg.gitea_url, None)
    writer = GiteaClient(cfg.gitea_url, token)
    app = create_app(
        e2e,
        pinger=_up,
        store=SqliteRunStore(e2e.sqlite_path),
        queue=FakeQueue(),
        forge=reader,
        executor=ForgeExecutor(writer, cfg.gitea_url, token),
    )
    llm = ScriptedLLM(
        ['{"files": ["invoicekit/discounts.py"], "test_ids": [], "symptom": "bulk tiers"}', fix]
    )
    run_id = ""
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as api:
                run_id = (await api.post("/runs", json={"pr_number": pr["number"]})).json()[
                    "run_id"
                ]
                run = (await api.get(f"/runs/{run_id}")).json()
                limits = SandboxLimits(image=IMAGE, cpus=1.0, memory="512m", timeout_s=120)
                async with DockerSandboxRunner(limits, f"unix://{_socket()}") as sandbox:
                    deps = Deps(
                        settings=e2e,
                        forge=reader,
                        llm=llm,
                        trace_dir=e2e.trace_dir,
                        sandbox=sandbox,
                        workspaces=Workspaces(e2e.workspace_dir, cfg.gitea_url),
                        gateway=GatewayClient("http://t", "e2e-secret", transport=transport),
                    )
                    ref = RunRef(
                        run_id=run_id,
                        repo=repo,
                        pr_number=pr["number"],
                        base_sha=run["base_sha"],
                        head_sha=run["head_sha"],
                        head_ref=run["head_ref"],
                        base_ref=run["base_ref"],
                    )
                    state = await run_pipeline(ref, deps)
        assert state.outcome is Outcome.REFUSED_POLICY, state.detail
        assert state.refusal is RefusalCode.WEAK_TEST
        trace = e2e.trace_dir / f"{run_id}.jsonl"
        assert verify_chain(trace).ok
        events = [json.loads(ln) for ln in trace.read_text().splitlines()]
        contract = next(e["data"] for e in events if e["kind"] == "contract")
        assert contract["passed"] is True  # the candidate really passed the full suite
        revert = next(e["data"] for e in events if e["kind"] == "revert_check")
        assert revert["still_passing"] == ["tests/test_discounts.py::test_bulk_tiers[50-1000]"]
        assert not [
            e
            for e in events
            if e["kind"] == "gateway_verdict" and e["data"]["kind"] == "push_commit"
        ]
        body = await asyncio.to_thread(_after, admin, repo, pr["number"], run_id, head)
        assert "weak_test" in body
        assert "CONTRACT_REVERT" in body
    finally:
        await asyncio.to_thread(_cleanup, admin, repo, pr["number"], run_id)
