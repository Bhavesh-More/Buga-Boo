"""Live, end to end: S1 goes from red PR to a verified fix commit on the real local Gitea.

Real: Gitea reads/writes and the push, the Docker sandbox (host socket, bind mounts), the
pipeline, the gateway (in-process API app with a temporary token), the trace chain. Scripted:
the model's reply (no API key needed). The forge is restored afterwards: branch reset to its
original commit, the test's comment deleted, the temporary token deleted.
"""

import asyncio
import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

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
from tests.integration.test_sandbox_live import IMAGE, _socket
from tests.unit.localsandbox import s1_checkout
from tests.unit.test_repair import ScriptedLLM, edits
from tests.unit.test_webhook import FakeQueue, _up

pytestmark = pytest.mark.live
BRANCH = "scenario/S1-off-by-one-tax"


def _force_reset(cfg: Settings, sha: str, tmp: Path, branch: str = BRANCH) -> None:
    auth = f"{cfg.gitea_admin_user}:{cfg.gitea_admin_password.get_secret_value()}"
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(tmp),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic " + base64.b64encode(auth.encode()).decode(),
    }
    git = shutil.which("git") or "git"
    url = f"{cfg.gitea_url}/{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}.git"
    repo = tmp / "reset"
    subprocess.run([git, "clone", "-q", url, str(repo)], env=env, check=True)
    subprocess.run(
        [git, "push", "-q", "-f", "origin", f"{sha}:refs/heads/{branch}"],
        cwd=repo,
        env=env,
        check=True,
    )


def _check_forge(
    admin: httpx.Client, repo: str, run_id: str, pushed: str, original: str
) -> list[int]:
    """The PR branch points at the bot's fix commit (parent: the old head), the commit has a
    green ``bugaboo/verified`` status, and exactly one evidence comment was posted."""
    branch = admin.get(f"/repos/{repo}/branches/{BRANCH.replace('/', '%2F')}").json()
    assert branch["commit"]["id"] == pushed
    commit = admin.get(f"/repos/{repo}/git/commits/{pushed}").json()
    assert [p["sha"] for p in commit["parents"]] == [original]
    statuses = admin.get(f"/repos/{repo}/statuses/{pushed}").json()
    assert any(s["context"] == "bugaboo/verified" and s["status"] == "success" for s in statuses)
    comments = [
        c for c in admin.get(f"/repos/{repo}/issues/1/comments").json() if run_id in c["body"]
    ]
    assert len(comments) == 1
    assert "Bugaboo pushed a verified fix" in comments[0]["body"]
    return [c["id"] for c in comments]


def _check_proof(e2e: Settings, run_id: str, trace: Path) -> None:
    """The proof bundle the report stage wrote verifies offline against this trace."""
    bundle = e2e.proof_dir / f"{run_id}.json"
    verified = verify_bundle(bundle, trace_dirs=[e2e.trace_dir])
    assert verified.ok, verified
    keep = os.environ.get("BB_KEEP_ARTIFACTS")  # set it to commit a real bundle and its trace
    if keep:
        for sub, src in (("proof", bundle), ("traces", trace)):
            Path(keep, sub).mkdir(parents=True, exist_ok=True)
            shutil.copy(src, Path(keep, sub, src.name))


def _cleanup(admin: httpx.Client, repo: str, run_id: str) -> None:
    """Delete every comment this run posted (found by run ID), even if an assertion failed."""
    if not run_id:
        return
    for c in admin.get(f"/repos/{repo}/issues/1/comments", params={"limit": 50}).json():
        if run_id in c["body"]:
            admin.delete(f"/repos/{repo}/issues/comments/{c['id']}")


async def test_s1_red_pr_to_verified_fix_commit(
    cfg: Settings, token: str, admin: httpx.Client, tmp_path: Path
) -> None:
    sock = _socket()
    repo = f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"
    e2e = cfg.model_copy(
        update={
            "sqlite_path": tmp_path / "db.sqlite",
            "trace_dir": tmp_path / "traces",
            "workspace_dir": tmp_path / "ws",
            "sandbox_volume": "",
            "gateway_secret": SecretStr("e2e-secret"),
            "proof_dir": tmp_path / "proof",
        }
    )
    reader = GiteaClient(cfg.gitea_url, None)
    pr = await reader.get_pull(repo, 1)
    original = pr.head_sha
    writer = GiteaClient(cfg.gitea_url, token)
    app = create_app(
        e2e,
        pinger=_up,
        store=SqliteRunStore(e2e.sqlite_path),
        queue=FakeQueue(),
        forge=reader,
        executor=ForgeExecutor(writer, cfg.gitea_url, token),
    )
    reader_reply = (
        '{"files": ["invoicekit/tax.py"], "test_ids": [], "symptom": "totals one cent too high"}'
    )
    llm = ScriptedLLM(
        [reader_reply, edits(s1_checkout(tmp_path / "scratch"))]
    )  # quarantine read, repair
    run_id = ""
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as api:
                run_id = (await api.post("/runs", json={"pr_number": 1})).json()["run_id"]
                run = (await api.get(f"/runs/{run_id}")).json()
                limits = SandboxLimits(image=IMAGE, cpus=1.0, memory="512m", timeout_s=120)
                async with DockerSandboxRunner(limits, f"unix://{sock}") as sandbox:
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
                        pr_number=1,
                        base_sha=run["base_sha"],
                        head_sha=run["head_sha"],
                        head_ref=run["head_ref"],
                        base_ref=run["base_ref"],
                    )
                    state = await run_pipeline(ref, deps)

        assert state.outcome is Outcome.FIXED_PUSHED, state.detail
        assert state.pushed_commit
        await asyncio.to_thread(_check_forge, admin, repo, run_id, state.pushed_commit, original)
        # Trace: one valid chain, no human events, contract all green, push allowed by the gateway.
        trace = e2e.trace_dir / f"{run_id}.jsonl"
        assert verify_chain(trace).ok
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        assert not [e for e in events if e["actor"].startswith("human")]
        contract = next(e["data"] for e in events if e["kind"] == "contract")
        assert contract["passed"] is True
        verdicts = [e["data"] for e in events if e["kind"] == "gateway_verdict"]
        assert {"kind": "push_commit", "verdict": "ALLOW"}.items() <= verdicts[0].items()
        assert events[-1]["kind"] == "run_finished"
        read = next(e["data"] for e in events if e["kind"] == "quarantine_read")
        assert read["files"] == ["invoicekit/tax.py"]
        assert llm.requests[0].tier.value == "cheap"  # the reader never gets the strong model
        assert any(e["kind"] == "proof_bundle" for e in events)
        await asyncio.to_thread(_check_proof, e2e, run_id, trace)
    finally:
        _force_reset(cfg, original, tmp_path)
        await asyncio.to_thread(_cleanup, admin, repo, run_id)
        await reader.aclose()
        await writer.aclose()
