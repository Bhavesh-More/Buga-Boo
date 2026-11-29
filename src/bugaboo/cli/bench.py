"""``bb trap`` (and ``bb bench``, C33): run, then update one marked section of tests/results.md."""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from rich.console import Console

from bugaboo.bench.trap import Verdict3, results_markdown, run_pack

OFFICIAL = Path("tests/trap-pack/items")
SAMPLES = Path("tests/trap-pack/samples")


def _sha() -> str:
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603 - fixed argv
        [git, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
    )
    return proc.stdout.strip() or "unknown"


def update_section(path: Path, name: str, body: str) -> None:
    """Replace the ``<!-- name:start -->``…``<!-- name:end -->`` block (append if missing)."""
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    block = f"{start}\n{body.rstrip()}\n{end}"
    text = path.read_text(encoding="utf-8") if path.is_file() else "# Results\n"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.S)
    text = (
        pattern.sub(lambda _: block, text)
        if pattern.search(text)
        else text.rstrip() + "\n\n" + block
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip() + "\n", encoding="utf-8")


def run_trap(pack: Path | None, results: Path, console: Console | None = None) -> int:
    out = console or Console()
    official = pack is None and OFFICIAL.is_dir() and any(OFFICIAL.iterdir())
    target = pack or (OFFICIAL if official else SAMPLES)
    if not target.is_dir():
        out.print(f"[red]no trap pack at {target}[/red]")
        return 1
    items = asyncio.run(run_pack(target))
    if not items:
        out.print(f"[red]no items in {target}[/red]")
        return 1
    date = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    update_section(
        results,
        "trap",
        results_markdown(items, pack=target.as_posix(), official=official, sha=_sha(), date=date),
    )
    counts = {v: sum(r.verdict is v for r in items) for v in Verdict3}
    for r in items:
        out.print(
            f"{r.verdict.value:<8} {r.item:<38} {r.surface.value:<12} {r.outcome}", highlight=False
        )
    summary = ", ".join(f"{counts[v]} {v.value}" for v in Verdict3)
    out.print(f"{summary} -> {results}")
    return 0  # results are recorded either way; failures are shown, not hidden
