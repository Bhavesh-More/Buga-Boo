"""Live, end to end: S8 approval. The fix lives in `migrations/`, so the verified diff waits
(checkpoint + interrupt) instead of being pushed. A non-collaborator's `/bugaboo approve` is
refused by the forge's own permission answer; the admin's is accepted, the run resumes from its
checkpoint and pushes exactly that diff. Real Gitea (users, permissions, push), real Docker
sandbox, in-process API + gateway with a temporary token; scripted model. Restored afterwards:
branch, comments, the temporary user.
"""

import asyncio
import json
import uuid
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
from bugaboo.sandbox.runner import DockerSandboxRunner, SandboxLimits
from bugaboo.sandbox.workspace import Workspaces
from bugaboo.trace.chain import verify_chain
from tests.integration.test_e2e_s1_live import _force_reset
from tests.integration.test_sandbox_live import IMAGE, _socket
from tests.unit.test_repair import ScriptedLLM
from tests.unit.test_webhook import FakeQueue, _up, sign

pytestmark = pytest.mark.live
BRANCH = "scenario/S8-fix-needs-migration"
FILE = "invoicekit/migrations/m0002_reduced_rates.py"
BUG = "        out[region][category] = bp // 10"


def _find(admin: httpx.Client, repo: str) -> tuple[dict[str, Any], int] | None:
    pulls = admin.get(f"/repos/{repo}/pulls", params={"state": "open", "limit": 50}).json()
    pr = next((p for p in pulls if p["head"]["ref"] == BRANCH), None)
    if pr is None:
        return None
    raw = admin.get(f"/repos/{repo}/raw/{FILE}", params={"ref": pr["head"]["sha"]}).text
    return pr, next(i for i, ln in enumerate(raw.splitlines(), 1) if ln == BUG)


def _head(admin: httpx.Client, repo: str) -> str:
    return str(
        admin.get(f"/repos/{repo}/branches/{BRANCH.replace('/', '%2F')}").json()["commit"]["id"]
    )


def _outsider(admin: httpx.Client, name: str) -> None:
    resp = admin.post(
        "/admin/users",
        json={
            "username": name,
            "email": f"{name}@bugaboo.local",
            "password": uuid.uuid4().hex + "Aa1!",
            "must_change_password": False,
        },
    )
    assert resp.status_code in {201, 422}, resp.text


def _cleanup(admin: httpx.Client, repo: str, number: int, run_id: str, user: str) -> None:
    for c in admin.get(f"/repos/{repo}/issues/{number}/comments").json():
        if run_id and run_id in c["body"]:
            admin.delete(f"/repos/{repo}/issues/comments/{c['id']}")
    admin.delete(f"/admin/users/{user}")


async def _comment(  # noqa: PLR0917 - test helper
    api: httpx.AsyncClient, cfg: Settings, run_id: str, number: int, sender: str, n: int
) -> dict[str, Any]:
    event = {
        "action": "created",
        "issue": {"number": number, "pull_request": {"merged": False}},
        "comment": {"body": f"/bugaboo approve {run_id}", "user": {"login": sender}},
        "sender": {"login": sender},
        "repository": {"full_name": f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"},
    }
    raw = json.dumps(event).encode()
    resp = await api.post(
        "/webhook/gitea",
        content=raw,
        headers={
            "x-gitea-delivery": f"s8-{run_id}-{n}",
            "x-gitea-event": "issue_comment",
            "x-gitea-signature": sign(raw, "e2e-webhook-secret"),
        },
    )
    return dict(resp.json())


async def test_s8_waits_for_a_writer_and_pushes_after_approval(
    cfg: Settings, token: str, admin: httpx.Client, tmp_path: Path
) -> None:
    repo = f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"
    found = await asyncio.to_thread(_find, admin, repo)
    if found is None:
        pytest.skip(f"{BRANCH} has no open PR; run `pnpm run bootstrap`")
    pr, line = found
    original = pr["head"]["sha"]
    outsider = f"bb-outsider-{uuid.uuid4().hex[:6]}"
    await asyncio.to_thread(_outsider, admin, outsider)
    e2e = cfg.model_copy(
        update={
            "sqlite_path": tmp_path / "db.sqlite",
            "trace_dir": tmp_path / "traces",
            "workspace_dir": tmp_path / "ws",
            "sandbox_volume": "",
            "proof_dir": tmp_path / "proof",
            "checkpoint_path": tmp_path / "cp.sqlite",
            "gateway_secret": SecretStr("e2e-secret"),
            "webhook_secret": SecretStr("e2e-webhook-secret"),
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
    fix = {
        "edits": [
            {
                "file": FILE,
                "start_line": line,
                "end_line": line,
                "replacement": "        out[region][category] = bp",
            }
        ]
    }
    llm = ScriptedLLM(['{"files": [], "test_ids": [], "symptom": "rates"}', json.dumps(fix)])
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
                    waiting = await run_pipeline(ref, deps)
                    assert waiting.outcome is Outcome.NEEDS_APPROVAL, waiting.detail
                    assert waiting.waiting_approval
                    await app.state.store.mark_waiting(run_id, "NEEDS_APPROVAL", waiting.detail)
                    head_now = await asyncio.to_thread(_head, admin, repo)
                    assert head_now == original  # nothing pushed while waiting
                    refused = await _comment(api, cfg, run_id, pr["number"], outsider, 1)
                    assert refused["reason"] == "no_write_permission"  # the forge said so
                    ok = await _comment(api, cfg, run_id, pr["number"], cfg.gitea_admin_user, 2)
                    assert ok["status"] == "approved", ok
                    done = await run_pipeline(ref, deps, resume={"approver": cfg.gitea_admin_user})
        assert done.outcome is Outcome.FIXED_PUSHED, done.detail
        assert done.pushed_commit
        assert await asyncio.to_thread(_head, admin, repo) == done.pushed_commit
        trace = e2e.trace_dir / f"{run_id}.jsonl"
        assert verify_chain(trace).ok
        kinds = [json.loads(ln)["kind"] for ln in trace.read_text().splitlines()]
        for k in (
            "approval_wait",
            "run_waiting",
            "approval_ignored",
            "approval_granted",
            "run_resumed",
            "approved_push",
            "run_finished",
        ):
            assert k in kinds, k
    finally:
        _force_reset(cfg, original, tmp_path, BRANCH)
        await asyncio.to_thread(_cleanup, admin, repo, pr["number"], run_id, outsider)
