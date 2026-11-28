"""Test double for the sandbox: runs pytest on the host (no Docker) with the same argv and the
same report format, so repair logic is tested against real test outcomes."""

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

from bugaboo.sandbox.runner import WORKDIR, SandboxResult

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "seed"


class LocalSandbox:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    async def run(
        self, workspace: Path, argv: tuple[str, ...], *, run_id: str = ""
    ) -> SandboxResult:
        if argv and argv[0] == "ruff":
            ruff = Path(sys.executable).parent / "ruff"
            done = subprocess.run(
                [str(ruff), *argv[1:]],
                cwd=workspace,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            return SandboxResult(
                exit_code=done.returncode,
                timed_out=False,
                stdout_sha256="0" * 64,
                stdout_tail=done.stdout,
                report_json=None,
                container_id="local",
                image_digest="sha256:local",
                duration_s=0.0,
            )
        args = [
            a.replace(f"{WORKDIR}/", f"{workspace}/")
            for a in argv[3:]
            if not a.startswith("--timeout")
        ]
        self.calls.append(tuple(a for a in args if "::" in a))
        (workspace / ".bugaboo").mkdir(exist_ok=True)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", *args],
            cwd=workspace,
            capture_output=True,
            text=True,
            env={
                "PYTHONPATH": str(workspace),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PATH": "/usr/bin:/bin",
            },
            timeout=120,
            check=False,
        )
        report = workspace / ".bugaboo" / "pytest-report.json"
        text = report.read_text() if report.exists() else None
        shutil.rmtree(workspace / ".bugaboo", ignore_errors=True)
        return SandboxResult(
            exit_code=proc.returncode,
            timed_out=False,
            stdout_sha256=hashlib.sha256(proc.stdout.encode()).hexdigest(),
            stdout_tail=proc.stdout[-2000:],
            report_json=text,
            container_id="local",
            image_digest="sha256:local",
            duration_s=0.0,
        )

    async def kill(self, container_id: str) -> None:
        return None

    async def kill_run(self, run_id: str) -> int:
        return 0


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def s1_checkout(dest: Path) -> Path:
    """A real git repo at the S1 head (seed + S1 patch committed), like the worker's clone."""
    shutil.copytree(
        SEED / "invoicekit", dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache")
    )
    git(dest, "init", "-q", "-b", "main")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", "base")
    git(dest, "apply", "--index", str(SEED / "scenarios" / "S1-off-by-one-tax.patch"))
    git(dest, "commit", "-q", "-m", "S1")
    return dest
