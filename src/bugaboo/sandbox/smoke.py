"""In-stack sandbox smoke test: ``pnpm run sandbox:smoke`` (runs inside the worker container).

Clones a branch of the seeded repo from the local Gitea into a fresh workspace, runs its tests
in a sandbox through the socket proxy (named-volume sub-path mount), prints the outcome as
JSON and removes the workspace. Exercises exactly the path the reproduce stage (C08) will use.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import uuid

from bugaboo.config import get_settings
from bugaboo.log import configure_logging
from bugaboo.sandbox.lang import run_argv
from bugaboo.sandbox.pytest_report import parse_report
from bugaboo.sandbox.runner import DockerSandboxRunner

DEFAULT_BRANCH = "scenario/S1-off-by-one-tax"


async def smoke(branch: str) -> dict[str, object]:
    s = get_settings()
    workspace = s.workspace_dir / f"smoke-{uuid.uuid4().hex[:8]}"
    workspace.parent.mkdir(parents=True, exist_ok=True)
    remote = f"{s.gitea_url.rstrip('/')}/{s.gitea_repo_owner}/{s.gitea_repo_name}.git"
    git = shutil.which("git") or "git"
    argv = [git, "clone", "-q", "--depth", "1", "-b", branch, remote, str(workspace)]
    await asyncio.to_thread(subprocess.run, argv, check=True)  # public read-only clone
    try:
        async with DockerSandboxRunner.from_settings(s) as runner:
            result = await runner.run(workspace, run_argv(workspace), run_id="smoke")
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
    outcomes = parse_report(result.report_json) if result.report_json else None
    return {
        "branch": branch,
        "mount": "volume-subpath" if s.sandbox_volume else "bind",
        "exit_code": result.exit_code,
        "timed_out": result.timed_out,
        "passed": len(outcomes.passed) if outcomes else None,
        "failed": sorted(outcomes.failed) if outcomes else None,
        "image": result.image_digest,
        "duration_s": result.duration_s,
    }


def main() -> None:
    configure_logging("WARNING")
    branch = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BRANCH
    summary = asyncio.run(smoke(branch))
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")
    sys.exit(0 if summary["passed"] is not None else 1)


if __name__ == "__main__":
    main()
