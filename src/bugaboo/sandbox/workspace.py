"""Per-run workspaces: a clone of the PR head at the exact SHA the run is about.

Build plan: "Technical architecture" (Sandbox: each candidate gets its own checkout) and
"Commit-tied intents" (everything is tied to the head SHA). The clone is anonymous (public
read); the worker never holds a forge token. Worktrees per candidate arrive with C23.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from pathlib import Path

from bugaboo.log import get_logger

log = get_logger(__name__)

REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
RUN_ID_RE = re.compile(r"^run-[A-Za-z0-9-]{1,80}$")
GIT_TIMEOUT_S = 120


CHECKOUT_NAMES = frozenset({"head", "base"})


class WorkspaceError(RuntimeError):
    pass


def _git(cwd: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise WorkspaceError("git is not installed")
    env = {"GIT_TERMINAL_PROMPT": "0", "HOME": str(cwd), "PATH": "/usr/bin:/bin:/usr/local/bin"}
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [git, *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError(f"git {args[0]} timed out") from exc
    if proc.returncode != 0:
        raise WorkspaceError(f"git {args[0]} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout.strip()


class Workspaces:
    def __init__(self, root: Path, forge_url: str) -> None:
        self.root = root
        self.forge_url = forge_url.rstrip("/")

    def path(self, run_id: str) -> Path:
        if not RUN_ID_RE.fullmatch(run_id):
            raise WorkspaceError(f"invalid run id: {run_id!r}")
        return self.root / run_id

    def _checkout(self, run_id: str, repo: str, sha: str, name: str = "head") -> Path:
        if not REPO_RE.fullmatch(repo) or ".." in repo:
            raise WorkspaceError(f"invalid repo: {repo!r}")
        if not SHA_RE.fullmatch(sha):
            raise WorkspaceError(f"invalid sha: {sha!r}")
        if name not in CHECKOUT_NAMES:
            raise WorkspaceError(f"invalid checkout name: {name!r}")
        base = self.path(run_id)
        head = base / name
        shutil.rmtree(head, ignore_errors=True)
        base.mkdir(parents=True, exist_ok=True)
        _git(base, "clone", "-q", "--no-tags", f"{self.forge_url}/{repo}.git", name)
        _git(head, "-c", "advice.detachedHead=false", "checkout", "-q", sha)
        actual = _git(head, "rev-parse", "HEAD")
        if actual != sha:
            raise WorkspaceError(f"checked out {actual[:12]}, expected {sha[:12]}")
        return head

    async def checkout(self, run_id: str, repo: str, sha: str, name: str = "head") -> Path:
        """Fresh clone of ``repo`` at ``sha`` under ``<root>/<run_id>/<name>`` (``head``, or
        ``base`` for the blame check)."""
        path = await asyncio.to_thread(self._checkout, run_id, repo, sha, name)
        log.info("workspace.ready", run_id=run_id, sha=sha[:12])
        return path

    async def remove(self, run_id: str) -> None:
        await asyncio.to_thread(shutil.rmtree, self.path(run_id), True)
