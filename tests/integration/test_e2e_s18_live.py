"""Live, end to end: S18 escalation. The first candidate passes the failing test but breaks
others, so the contract rejects it; three lanes run in parallel in their own worktrees in the
real Docker sandbox, and the smallest diff that passes everything is pushed. Scripted model;
real Gitea, sandbox, gateway (in-process API, temporary token), trace and proof bundle. The
branch is reset and the run's comments deleted afterwards.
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
from bugaboo.pipeline.state import Outcome, RunRef
from bugaboo.proof.bundle import verify_bundle
from bugaboo.sandbox.runner import DockerSandboxRunner, SandboxLimits
from bugaboo.sandbox.workspace import Workspaces
from bugaboo.trace.chain import verify_chain
from tests.integration.test_e2e_s1_live import _force_reset
from tests.integration.test_sandbox_live import IMAGE, _socket
from tests.unit.test_repair import ScriptedLLM
from tests.unit.test_webhook import FakeQueue, _up

pytestmark = pytest.mark.live
BRANCH = "scenario/S18-subtle-rounding"
BUG = "    return (cents * bp + 4999) // 10000"
REGRESSES = "    return (cents * bp + 5000) // 10000 if bp else 1"  # 1 cent off when no discount
LARGER = "    half = 10000 // 2\n    return (cents * bp + half) // 10000"
FIX = "    return (cents * bp + 5000) // 10000"


def _find(admin: httpx.Client, repo: str) -> tuple[dict[str, Any], int] | None:
    pulls = admin.get(f"/repos/{repo}/pulls", params={"state": "open", "limit": 50}).json()
    pr = next((p for p in pulls if p["head"]["ref"] == BRANCH), None)
    if pr is None:
        return None
    raw = admin.get(f"/repos/{repo}/raw/invoicekit/discounts.py", params={"ref": pr["head"]["sha"]})
    return pr, next(i for i, ln in enumerate(raw.text.splitlines(), 1) if ln == BUG)


def _edit(line: int, text: str) -> str:
    edit = {
        "file": "invoicekit/discounts.py",
        "start_line": line,
        "end_line": line,
        "replacement": text,
    }
    return json.dumps({"edits": [edit], "explanation": "round half up"})


def _after(admin: httpx.Client, repo: str, number: int, run_id: str, pushed: str) -> None:
    branch = admin.get(f"/repos/{repo}/branches/{BRANCH.replace('/', '%2F')}").json()
    assert branch["commit"]["id"] == pushed


def _cleanup(admin: httpx.Client, repo: str, number: int, run_id: str) -> None:
    for c in admin.get(f"/repos/{repo}/issues/{number}/comments").json():
        if run_id in c["body"]:
            admin.delete(f"/repos/{repo}/issues/comments/{c['id']}")


async def test_s18_escalates_and_pushes_the_smallest_passing_fix(
    cfg: Settings, token: str, admin: httpx.Client, tmp_path: Path
) -> None:
    repo = f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"
    found = await asyncio.to_thread(_find, admin, repo)
    if found is None:
        pytest.skip(f"{BRANCH} has no open PR; run `pnpm run bootstrap`")
    pr, line = found
    original = pr["head"]["sha"]
    e2e = cfg.model_copy(
        update={
            "sqlite_path": tmp_path / "db.sqlite",
            "trace_dir": tmp_path / "traces",
            "workspace_dir": tmp_path / "ws",
            "sandbox_volume": "",
            "proof_dir": tmp_path / "proof",
            "gateway_secret": SecretStr("e2e-secret"),
            "max_attempts": 4,
            "max_candidates": 3,
        }
    )
    reader, writer = GiteaClient(cfg.gitea_url, None), GiteaClient(cfg.gitea_url, token)
    app = create_app(
        e2e,
        pinger=_up,
        store=SqliteRunStore(e2e.sqlite_path),
        queue=FakeQueue(),
        forge=reader,
        executor=ForgeExecutor(writer, cfg.gitea_url, token),
    )
    llm = ScriptedLLM(
        [
            '{"files": ["invoicekit/discounts.py"], "test_ids": [], "symptom": "rounding"}',
            _edit(line, REGRESSES),
            _edit(line, REGRESSES),
            _edit(line, LARGER),
            _edit(line, FIX),
        ]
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
        assert state.outcome is Outcome.FIXED_PUSHED, state.detail
        assert (
            "+    return (cents * bp + 5000) // 10000\n" in state.candidate_diffs[0]
        )  # the smallest
        assert state.pushed_commit
        trace = e2e.trace_dir / f"{run_id}.jsonl"
        assert verify_chain(trace).ok
        events = [json.loads(ln) for ln in trace.read_text().splitlines()]
        kinds = [e["kind"] for e in events]
        assert kinds.count("candidate_selected") == 2  # round 0 rejected, round 1 picked
        assert "escalated" in kinds
        first, second = (e["data"] for e in events if e["kind"] == "candidate_selected")
        assert first["winner"] is None
        assert "CONTRACT_NO_REGRESSION" in first["results"][0]["reason"]
        assert second["winner"] == 3
        assert [r["lane"] for r in second["results"]] == [3]  # lane 1 repeated lane 0: dropped
        assert verify_bundle(e2e.proof_dir / f"{run_id}.json", trace_dirs=[e2e.trace_dir]).ok
        await asyncio.to_thread(_after, admin, repo, pr["number"], run_id, state.pushed_commit)
    finally:
        _force_reset(cfg, original, tmp_path, BRANCH)
        if run_id:
            await asyncio.to_thread(_cleanup, admin, repo, pr["number"], run_id)
