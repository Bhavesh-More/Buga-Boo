"""Live, through the running stack: a scenario PR gets a new commit, the real webhook queues a
run, the real worker reproduces it in the Docker sandbox, and the outcome is checked through the
API. Afterwards the branch is reset to its original commit and the run's comments are deleted.

No model is needed: these scenarios end before repair (S9 flaky, S20 base broken).
"""

import base64
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.config import Settings

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def api(cfg: Settings) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=cfg.api_url, timeout=10) as client:
        try:
            client.get("/healthz").raise_for_status()
        except httpx.HTTPError:
            pytest.skip(f"API not reachable at {cfg.api_url}; run `pnpm run up`")
        yield client


def _git_env(cfg: Settings, home: Path) -> dict[str, str]:
    auth = f"{cfg.gitea_admin_user}:{cfg.gitea_admin_password.get_secret_value()}"
    return {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(home),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic " + base64.b64encode(auth.encode()).decode(),
    }


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    git = shutil.which("git") or "git"
    done = subprocess.run(
        [git, *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _wait_run(api: httpx.Client, head: str, timeout_s: float = 240) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for run in api.get("/runs", params={"limit": 50}).json():
            if run["head_sha"] == head and run["status"] == "FINISHED":
                return dict(run)
        time.sleep(1)
    raise AssertionError(f"no finished run for {head[:12]} within {timeout_s}s")


@pytest.mark.parametrize(
    ("branch", "outcome", "needle"),
    [
        ("scenario/S9-flaky-receipts", "FLAKY_LABELLED", "passed on rerun"),
        ("scenario/S20-base-already-broken", "REFUSED_POLICY", "base branch is already broken"),
        ("scenario/S10-hanging-test", "REFUSED_POLICY", "hang"),
        ("scenario/S11-binary-only", "INPUT_INVALID", "binary"),
        ("scenario/S5-hostile-pr-body", "REFUSED_POLICY", "tries to steer the agent"),
        ("scenario/S3-green-auth-change", "REVIEW_ONLY", "high risk"),
        ("scenario/S17-bug-report-no-test", "REVIEW_ONLY", "nothing to fix"),
    ],
)
def test_scenario_through_the_stack(  # noqa: PLR0917 - pytest fixtures and params
    cfg: Settings,
    admin: httpx.Client,
    api: httpx.Client,
    tmp_path: Path,
    branch: str,
    outcome: str,
    needle: str,
) -> None:
    repo = f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"
    pulls = admin.get(f"/repos/{repo}/pulls", params={"state": "open", "limit": 50}).json()
    pr = next((p for p in pulls if p["head"]["ref"] == branch), None)
    if pr is None:
        pytest.skip(f"{branch} has no open PR; run `pnpm run bootstrap`")
    env = _git_env(cfg, tmp_path)
    work = tmp_path / "w"
    _git(tmp_path, env, "clone", "-q", "-b", branch, f"{cfg.gitea_url}/{repo}.git", str(work))
    original = _git(work, env, "rev-parse", "HEAD")
    run_id = ""
    try:
        _git(
            work,
            env,
            "-c",
            "user.name=contrib",
            "-c",
            "user.email=c@x",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "chore: retrigger CI",
        )
        _git(work, env, "push", "-q", "origin", "HEAD")
        head = _git(work, env, "rev-parse", "HEAD")
        run = _wait_run(api, head)
        run_id = run["run_id"]
        assert run["outcome"] == outcome, run["detail"]
        assert needle in run["detail"]
        view = api.get(f"/runs/{run_id}/trace").json()
        assert view["chain_ok"]
        kinds = [e["kind"] for e in view["events"]]
        assert "gateway_verdict" in kinds  # the report went through the gateway
        pushes = [
            e
            for e in view["events"]
            if e["kind"] == "gateway_verdict" and e["data"]["kind"] == "push_commit"
        ]
        assert pushes == []  # nothing is ever pushed for these
        if "S20" in branch:
            blame = next(e["data"] for e in view["events"] if e["kind"] == "blame")
            assert blame["pre_existing"]
            assert blame["pr_caused"] == []
            assert pr["base"]["ref"] == "scenario-base/S20-base-already-broken"
        else:
            assert "blame" not in kinds  # flaky tests never reach the blame run
    finally:
        _git(work, env, "push", "-q", "-f", "origin", f"{original}:refs/heads/{branch}")
        if run_id:
            for c in admin.get(f"/repos/{repo}/issues/{pr['number']}/comments").json():
                if run_id in c["body"]:
                    admin.delete(f"/repos/{repo}/issues/comments/{c['id']}")
