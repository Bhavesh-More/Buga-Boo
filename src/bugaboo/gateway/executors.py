"""The only code that performs forge writes, with the forge token. Called by ``Gateway`` only.

Build plan: "Technical architecture" (the gateway holds the only forge token) and WOW feature 1
(push the verified fix to the PR branch). A push applies the verified diff on a fresh clone of
the PR branch, refuses if the branch moved, and is never forced.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Protocol

from bugaboo.forge.client import CommitState, GiteaClient

BOT_NAME = "bugaboo-bot"
BOT_EMAIL = "bugaboo-bot@bugaboo.local"
STATUS_CONTEXT = "bugaboo/verified"


class ExecutionError(RuntimeError):
    """The forge write was attempted and failed (or was refused by the forge)."""


class HeadMovedError(ExecutionError):
    """The PR branch is no longer at the SHA the intent was recorded for."""


class Executor(Protocol):
    async def comment(self, repo: str, pr: int, body: str, idem_key: str) -> dict[str, Any]: ...

    async def status(self, repo: str, sha: str, state: str, description: str) -> dict[str, Any]: ...

    async def push(
        self, repo: str, branch: str, head_sha: str, diff: str, message: str
    ) -> dict[str, Any]: ...


class ForgeExecutor:
    def __init__(self, forge: GiteaClient, forge_url: str, token: str | None) -> None:
        self.forge = forge
        self.forge_url = forge_url.rstrip("/")
        self._token = token

    def drop_token(self) -> None:
        """Kill switch ``revoke``: forget the token for pushes and API writes."""
        self._token = None
        self.forge.drop_token()

    async def comment(self, repo: str, pr: int, body: str, idem_key: str) -> dict[str, Any]:
        comment_id = await self.forge.post_comment(repo, pr, body, idem_key=idem_key)
        return {"comment_id": comment_id}

    async def status(self, repo: str, sha: str, state: str, description: str) -> dict[str, Any]:
        await self.forge.set_status(
            repo, sha, CommitState(state), context=STATUS_CONTEXT, description=description
        )
        return {"context": STATUS_CONTEXT, "state": state}

    async def push(
        self, repo: str, branch: str, head_sha: str, diff: str, message: str
    ) -> dict[str, Any]:
        if not self._token:
            raise ExecutionError("no forge token: run `pnpm run bootstrap`")
        return await asyncio.to_thread(self._push, repo, branch, head_sha, diff, message)

    def _git(self, cwd: Path, *args: str, stdin: str | None = None) -> str:
        git = shutil.which("git") or "git"
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(cwd),
            "GIT_TERMINAL_PROMPT": "0",
            # The token travels in an env-configured header: never in argv, a URL, or a log.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: token {self._token}",
            "GIT_AUTHOR_NAME": BOT_NAME,
            "GIT_AUTHOR_EMAIL": BOT_EMAIL,
            "GIT_COMMITTER_NAME": BOT_NAME,
            "GIT_COMMITTER_EMAIL": BOT_EMAIL,
        }
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [git, *args],
            cwd=cwd,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            raise ExecutionError(f"git {args[0]} failed: {proc.stderr.strip()[:300]}")
        return proc.stdout.strip()

    def _push(
        self, repo: str, branch: str, head_sha: str, diff: str, message: str
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            url = f"{self.forge_url}/{repo}.git"
            self._git(work, "clone", "-q", "--single-branch", "--branch", branch, url, "repo")
            repo_dir = work / "repo"
            current = self._git(repo_dir, "rev-parse", "HEAD")
            if current != head_sha:
                raise HeadMovedError(
                    f"{branch} is at {current[:12]}, intent was for {head_sha[:12]}"
                )
            self._git(repo_dir, "apply", "--index", "--whitespace=nowarn", "-", stdin=diff)
            self._git(repo_dir, "commit", "-q", "-m", message)
            commit = self._git(repo_dir, "rev-parse", "HEAD")
            # Fast-forward only: no `--force`, so a moved branch is rejected by the forge too.
            self._git(repo_dir, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return {"commit": commit, "branch": branch, "parent": head_sha}
