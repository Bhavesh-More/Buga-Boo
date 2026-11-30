"""``bb verify <proof.json>``: every offline check of a proof bundle, and ``--rerun`` (needs the
forge and the sandbox): the failing tests must fail at the head commit and pass with the diff."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

from rich.console import Console
from rich.table import Table

from bugaboo.config import Settings, get_settings
from bugaboo.proof.bundle import ProofBundle, VerifyReport, load_bundle, verify_bundle
from bugaboo.sandbox.lang import run_argv
from bugaboo.sandbox.pytest_report import parse_report
from bugaboo.sandbox.runner import DockerSandboxRunner, SandboxError
from bugaboo.sandbox.workspace import WorkspaceError, Workspaces


async def _passing(sandbox: DockerSandboxRunner, ws: Path, tests: tuple[str, ...]) -> set[str]:
    result = await sandbox.run(ws, run_argv(ws, tests), run_id="run-verify")
    if result.report_json is None:
        raise SandboxError("no pytest report")
    return set(parse_report(result.report_json).passed)


def _apply(ws: Path, diff: str) -> None:
    git = shutil.which("git") or "git"
    subprocess.run(  # noqa: S603 - fixed argv, the diff goes in on stdin
        [git, "apply", "-"], cwd=ws, input=diff, text=True, check=True, capture_output=True
    )


async def rerun(bundle: ProofBundle, cfg: Settings) -> dict[str, bool]:
    """Fresh clone at head: the failing tests fail; with the bundle's diff applied they pass."""
    workspaces = Workspaces(cfg.workspace_dir / "verify", cfg.gitea_url)
    tests = bundle.failing_test_ids
    async with DockerSandboxRunner.from_settings(cfg) as sandbox:
        try:
            ws = await workspaces.checkout("run-verify", bundle.repo, bundle.head_sha)
            head_fails = not (set(tests) & await _passing(sandbox, ws, tests))
            await asyncio.to_thread(_apply, ws, bundle.diff)
            fix_passes = set(tests) <= await _passing(sandbox, ws, tests)
        finally:
            await workspaces.remove("run-verify")
    return {"rerun_head_fails": head_fails, "rerun_fix_passes": fix_passes}


def show(path: Path, report: VerifyReport, console: Console) -> None:
    table = Table(title=f"bb verify {path.name}: {'VERIFIED' if report.ok else 'NOT VERIFIED'}")
    table.add_column("check")
    table.add_column("result")
    table.add_column("detail", overflow="fold")
    for name, ok in report.checks.items():
        table.add_row(name, "ok" if ok else "FAIL", report.details.get(name, ""))
    console.print(table)


def verify_file(path: Path, *, with_rerun: bool = False, console: Console | None = None) -> int:
    out = console or Console()
    report = verify_bundle(path)
    if with_rerun and report.checks.get("schema"):
        try:
            report.checks |= asyncio.run(rerun(load_bundle(path), get_settings()))
        except (SandboxError, WorkspaceError, subprocess.CalledProcessError, OSError) as exc:
            report.checks["rerun"] = False
            report.details["rerun"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        report.ok = all(report.checks.values())
    show(path, report, out)
    return 0 if report.ok else 1
