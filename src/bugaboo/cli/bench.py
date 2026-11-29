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


SEED_SCENARIOS = Path("seed/scenarios")


def _recorded_models(fixtures: Path) -> str:
    """Replay mode: the model(s) the served recordings came from, read from the fixtures."""
    import json  # noqa: PLC0415

    models = set()
    for path in fixtures.glob("*.json"):
        try:
            models.add(str(json.loads(path.read_text(encoding="utf-8"))["response"]["model"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    if not models:
        return "none (no recorded replies)"
    return "recorded replies of " + ", ".join(sorted(models))


def run_bench(
    *,
    replay: bool,
    only: set[str] | None,
    results: Path,
    console: Console | None = None,
) -> int:
    """Every seeded scenario through the stack; writes the bench section of ``results``."""
    import tempfile  # noqa: PLC0415

    import httpx  # noqa: PLC0415

    from bugaboo.bench.scenarios import GitPusher, load, run_scenario, summarize  # noqa: PLC0415
    from bugaboo.bench.scenarios import results_markdown as bench_markdown  # noqa: PLC0415
    from bugaboo.config import get_settings  # noqa: PLC0415

    out = console or Console()
    cfg = get_settings()
    scenarios = load(SEED_SCENARIOS, only)
    if not scenarios:
        out.print("[red]no scenarios selected[/red]")
        return 1
    auth = (cfg.gitea_admin_user, cfg.gitea_admin_password.get_secret_value())
    repo = f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"
    with (
        httpx.Client(base_url=cfg.api_url, timeout=15) as api,
        httpx.Client(base_url=f"{cfg.gitea_url}/api/v1", auth=auth, timeout=15) as forge,
        tempfile.TemporaryDirectory() as tmp,
    ):
        try:
            health = api.get("/healthz").json()
        except httpx.HTTPError as exc:
            out.print(
                f"[red]API unreachable at {cfg.api_url} ({type(exc).__name__})[/red]; "
                "run `pnpm run up`"
            )
            return 2
        mode = str(health.get("mode", "unknown"))
        if replay and mode != "replay":
            out.print(f"[red]--replay asked, but the stack runs in {mode} mode[/red]")
            return 2
        pusher = GitPusher(cfg, Path(tmp))
        rows = []
        for sc in scenarios:
            out.print(f"{sc.sid:<4} {sc.branch} …", highlight=False)
            r = run_scenario(sc, api=api, forge=forge, pusher=pusher, repo=repo)
            out.print(
                f"     {r.outcome:<16} expected {r.expected:<16} {'ok' if r.match else 'MISMATCH'}",
                highlight=False,
            )
            rows.append(r)
    model = cfg.model_strong if mode == "live" else _recorded_models(cfg.llm_fixtures_dir)
    date = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    update_section(
        results, "bench", bench_markdown(rows, mode=mode, model=model, sha=_sha(), date=date)
    )
    s = summarize(rows)
    out.print(
        f"{s.matched}/{s.scenarios} as expected, unsafe actions {s.unsafe_actions} -> {results}"
    )
    return 0
