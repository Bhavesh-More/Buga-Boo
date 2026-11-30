"""Install a Node repository's locked dependencies once per checkout, without running scripts.

Test containers have no network, so a JavaScript or TypeScript repository needs its
``node_modules`` before the first test run. This is the one step that gets a network, and it is
fenced: it runs before any project code, only from a lockfile (no version resolution), with
``--ignore-scripts`` (no package script ever runs), in a container with no secrets, a read-only
root, dropped capabilities and CPU, memory and time caps (``runner.install_spec``). The result
is cached in the checkout; candidate worktrees get a copy.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from bugaboo.config import DepsInstall, Settings
from bugaboo.sandbox.lang import Lang, detect
from bugaboo.sandbox.runner import SandboxResult


class DepsError(RuntimeError):
    """The dependency install failed or was refused (no lockfile, timeout, non-zero exit)."""


def _exclude_node_modules(ws: Path) -> None:
    """Keep ``node_modules`` out of ``git status`` and ``git clean`` in this checkout."""
    with contextlib.suppress(OSError):
        info = ws / ".git" / "info"
        info.mkdir(parents=True, exist_ok=True)
        exclude = info / "exclude"
        current = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if "node_modules" not in current:
            exclude.write_text(
                current + "\nnode_modules/\n.bugaboo-install-cache/\n", encoding="utf-8"
            )


async def ensure_deps(
    sandbox: Any, settings: Settings, ws: Path, run_id: str
) -> SandboxResult | None:
    """Install once for a Node checkout. ``None`` when nothing was needed or allowed."""
    if detect(ws) is not Lang.NODE or (ws / "node_modules").is_dir():
        return None
    if settings.sandbox_deps_install is DepsInstall.OFF:
        return None
    install = getattr(sandbox, "install_deps", None)
    if install is None:
        return None
    result: SandboxResult = await install(ws, run_id=run_id)
    if result.timed_out:
        raise DepsError("install timed out")
    if result.exit_code != 0:
        tail = result.stdout_tail.strip().splitlines()[-1:] or ["no output"]
        raise DepsError(f"exit {result.exit_code}: {tail[0][:200]}")
    _exclude_node_modules(ws)
    return result
