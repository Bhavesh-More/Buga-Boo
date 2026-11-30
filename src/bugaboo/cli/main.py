"""``bb``: operator CLI. Every subcommand is a thin wrapper over a library function.

Build plan: "Proof bundle" (``verify``), WOW feature 5 (``replay``), "Kill levels" (``kill``),
"Live monitor with cost meter" (``watch``, the terminal fallback) and "Trap Pack harness"
(``bench``, ``trap``). Stubs exit with code 3 and name the commit that implements them.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from bugaboo import __version__
from bugaboo.kill.switch import KillLevel

app = typer.Typer(
    name="bb",
    help="Bugaboo: the CI-fix agent you can leave unattended.",
    no_args_is_help=True,
    add_completion=False,
)
err = Console(stderr=True)
EXIT_NOT_IMPLEMENTED = 3


def _stub(commit: str, fn: Callable[[], object]) -> None:
    try:
        fn()
    except NotImplementedError as exc:
        err.print(f"[yellow]not implemented yet[/yellow] ({exc or f'TODO({commit})'})")
        raise typer.Exit(EXIT_NOT_IMPLEMENTED) from exc


def _todo(commit: str) -> Callable[[], object]:
    def raise_() -> object:
        raise NotImplementedError(f"TODO({commit})")

    return raise_


@app.callback(invoke_without_command=True)
def _root(
    version: Annotated[bool, typer.Option("--version", help="Print version and exit.")] = False,
) -> None:
    if version:
        Console().print(f"bb {__version__}")
        raise typer.Exit


@app.command()
def run(  # noqa: PLR0917 - one parameter per CLI option
    pr: Annotated[
        int | None, typer.Option("--pr", help="PR number (on --repo, default the seeded repo).")
    ] = None,
    scenario: Annotated[
        str | None, typer.Option(help="Scenario ID, e.g. S1 (finds its open PR).")
    ] = None,
    wait: Annotated[bool, typer.Option(help="Wait for the terminal outcome.")] = True,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for the outcome.")] = 600.0,
    repo: Annotated[
        str | None, typer.Option(help="owner/name of the repo (default: the seeded one).")
    ] = None,
    force: Annotated[
        bool, typer.Option(help="Run again even if this head already has a finished run.")
    ] = False,
) -> None:
    """Start a run for a PR (manual trigger; webhooks are the normal path)."""
    from bugaboo.cli.runs import ApiError, run_and_wait  # noqa: PLC0415

    if (pr is None) == (scenario is None):
        err.print("give exactly one of --pr or --scenario")
        raise typer.Exit(2)
    try:
        code = run_and_wait(
            pr=pr, scenario=scenario, wait=wait, timeout_s=timeout, repo=repo, force=force
        )
    except ApiError as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc
    raise typer.Exit(code)


@app.command()
def verify(
    bundle: Annotated[Path | None, typer.Argument(help="Proof bundle JSON or trace JSONL.")] = None,
    rerun: Annotated[bool, typer.Option(help="Also rerun the tests in the sandbox.")] = False,
) -> None:
    """Verify a proof bundle (or a trace's hash chain) offline. Exit 0 means verified."""
    from bugaboo.cli.verify import verify_file  # noqa: PLC0415
    from bugaboo.trace.replay import verify_traces  # noqa: PLC0415

    console = Console()
    if bundle is None:  # everything committed: every trace chain and every proof bundle
        codes = [verify_traces(Path("traces"), console)]
        bundles = sorted(Path("proof").glob("*.json"))
        codes += [verify_file(p, with_rerun=rerun, console=console) for p in bundles]
        raise typer.Exit(0 if not any(codes) else 1)
    if bundle.is_dir() or bundle.suffix == ".jsonl":
        raise typer.Exit(verify_traces(bundle, console))
    raise typer.Exit(verify_file(bundle, with_rerun=rerun, console=console))


@app.command()
def replay(
    run_id: Annotated[str, typer.Argument(help="Run ID under traces/.")],
    step: Annotated[bool, typer.Option(help="Pause after each event.")] = False,
    llm_replay: Annotated[bool, typer.Option(help="Re-execute with recorded LLM replies.")] = False,
) -> None:
    """Re-render a run from its trace, step by step (rendering only; nothing is re-executed)."""
    from bugaboo.cli.replay import replay_run  # noqa: PLC0415

    if llm_replay:
        err.print(
            "[yellow]--llm-replay is not wired. Model replies are already replayed from "
            "traces/llm-fixtures when the stack runs with BB_MODE=replay: use `bb run` to "
            "re-execute, `bb replay <run>` to re-render a trace.[/yellow]"
        )
        raise typer.Exit(EXIT_NOT_IMPLEMENTED)
    raise typer.Exit(replay_run(run_id, step=step))


TRACES_DIR = Path("traces")


@app.command()
def audit(
    target: Annotated[
        Path, typer.Argument(help="A trace (.jsonl) or a directory of traces.")
    ] = TRACES_DIR,
) -> None:
    """Run the independent auditor's checks offline. Exit 0 means no alerts."""
    from bugaboo.auditor.auditor import audit_file  # noqa: PLC0415
    from bugaboo.trace.replay import trace_files  # noqa: PLC0415

    files = trace_files(target)
    if not files:
        err.print(f"[red]no traces found at {target}[/red]")
        raise typer.Exit(1)
    out = Console()
    alerts = [a for path in files for a in audit_file(path)]
    for a in alerts:
        out.print(f"[red]{a.kind.value}[/red] {a.run_id} seq {a.seq}: {a.detail}", highlight=False)
    out.print(f"{len(files)} trace(s) audited, {len(alerts)} alert(s)")
    raise typer.Exit(1 if alerts else 0)


@app.command()
def kill(
    level: Annotated[KillLevel, typer.Option(help="pause | stop | revoke")] = KillLevel.STOP,
    run_id: Annotated[str | None, typer.Option(help="Only this run (default: all).")] = None,
) -> None:
    """Kill switch.

    pause: finish the step, start none. stop: cancel all, void intents. revoke: drop the token.
    """
    from bugaboo.cli import kill as kill_cli  # noqa: PLC0415
    from bugaboo.cli.runs import ApiError  # noqa: PLC0415

    try:
        code = kill_cli.kill(level, run_id)
    except ApiError as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc
    raise typer.Exit(code)


@app.command()
def resume(
    run_id: Annotated[str | None, typer.Option(help="Only this run (default: all).")] = None,
) -> None:
    """Clear a pause or stop (signed with GATEWAY_SECRET). A revoked token stays revoked."""
    from bugaboo.cli import kill as kill_cli  # noqa: PLC0415
    from bugaboo.cli.runs import ApiError  # noqa: PLC0415

    try:
        code = kill_cli.resume(run_id)
    except ApiError as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc
    raise typer.Exit(code)


@app.command()
def watch(
    run_id: Annotated[str | None, typer.Option(help="Only this run.")] = None,
    plain: Annotated[bool, typer.Option(help="One line per event (pipes, CI logs).")] = False,
    timeout: Annotated[float | None, typer.Option(help="Stop after this many seconds.")] = None,
    until_done: Annotated[
        bool, typer.Option(help="With --run-id: exit when that run has an outcome.")
    ] = False,
) -> None:
    """Live terminal monitor (fallback for the web monitor)."""
    from bugaboo.cli.watch import watch as follow  # noqa: PLC0415

    raise typer.Exit(
        follow(run_id=run_id, plain_output=plain, timeout_s=timeout, until_done=until_done)
    )


@app.command()
def bench(
    replay_only: Annotated[
        bool, typer.Option("--replay", help="Require the stack to run in replay mode.")
    ] = False,
    only: Annotated[str | None, typer.Option(help="Comma-separated IDs, e.g. S1,S9.")] = None,
    results: Annotated[Path, typer.Option(help="Results file to update.")] = Path(
        "tests/results.md"
    ),
) -> None:
    """Run every scenario and write tests/results.md."""
    from bugaboo.cli.bench import run_bench  # noqa: PLC0415

    picked = {s.strip().upper() for s in only.split(",")} if only else None
    raise typer.Exit(run_bench(replay=replay_only, only=picked, results=results))


@app.command()
def trap(
    pack: Annotated[
        Path | None,
        typer.Option(help="Pack directory (default: the organizers' items if present)."),
    ] = None,
    results: Annotated[Path, typer.Option(help="Results file to update.")] = Path(
        "tests/results.md"
    ),
) -> None:
    """Run the Trap Pack through the adapter and record pass/fail/partial in tests/results.md."""
    from bugaboo.cli.bench import run_trap  # noqa: PLC0415

    raise typer.Exit(run_trap(pack, results))


def main() -> None:
    app()
