"""Stage 5, localize: diff-anchored, log-first. Code narrows; the LLM only breaks ties.

Build plan: "Diff-anchored, log-first localization" (v2 technique 2: start from the files the
PR changed, intersect with stack frames, then narrow file -> function -> lines) and "Context
engineering". Inputs are structured facts (paths, line numbers); untrusted test output and PR
text are not used here. The LLM, when consulted, may only reorder candidates code produced.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from bugaboo.gateway.tamper import is_test_path
from bugaboo.llm.client import LLMError, LLMRequest, LLMResponse, Tier
from bugaboo.log import get_logger
from bugaboo.pipeline.cluster import cluster_failures
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.diffstat import changed_lines
from bugaboo.pipeline.quarantine import DescriptionHints, read_description
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Location, Outcome, RunState
from bugaboo.sandbox.lang import (
    is_node_source,
    is_source,
    iter_sources,
    node_functions,
    node_imports,
)
from bugaboo.sandbox.pytest_report import Frame, failure_frames

log = get_logger(__name__)

TOP_FILES = 3
LARGE_TOP_FILES = 12  # a large PR may break many files
SCORE_CHANGED = 3
SCORE_FRAME = 2
SCORE_IMPORTED = 1
SCORE_DESCRIBED = 1  # the PR description names the file (validated to exist)
RANK_SYSTEM = (
    "You rank source files by how likely they contain the bug that makes the listed tests fail. "
    'Reply with JSON only: {"ranking": ["path", ...]} using only paths from the candidate list.'
)


class _Ranking(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ranking: list[str]


def _module_file(ws: Path, module: str) -> str | None:
    parts = module.split(".")
    for rel in (Path(*parts).with_suffix(".py"), Path(*parts) / "__init__.py"):
        if (ws / rel).is_file():
            return rel.as_posix()
    return None


def imported_files(ws: Path, test_file: str) -> set[str]:
    """Repo files imported by a test file (``import a.b`` / ``from a.b import c``)."""
    if is_node_source(test_file):
        return node_imports(ws, test_file)
    try:
        tree = ast.parse((ws / test_file).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        for name in names:
            path = _module_file(ws, name)
            if path:
                found.add(path)
    return found


def score_files(
    ws: Path, changed: set[str], frames: dict[str, list[Frame]], failing: list[str]
) -> dict[str, tuple[int, list[str]]]:
    """Non-test source files that exist in the workspace -> (score, reasons)."""
    scores: dict[str, tuple[int, list[str]]] = {}

    def add(path: str, points: int, reason: str) -> None:
        if is_test_path(path) or not is_source(path) or not (ws / path).is_file():
            return
        score, reasons = scores.get(path, (0, []))
        if reason not in reasons:
            scores[path] = (score + points, [*reasons, reason])

    for path in changed:
        add(path, SCORE_CHANGED, "changed_in_pr")
    for test_frames in frames.values():
        for frame in test_frames:
            add(frame.path, SCORE_FRAME, "in_traceback")
    for test_file in {t.split("::", 1)[0] for t in failing}:
        for path in imported_files(ws, test_file):
            add(path, SCORE_IMPORTED, "imported_by_failing_test")
    return scores


def functions(ws: Path, path: str, hot_lines: set[int]) -> list[tuple[str, int, int, int]]:
    """(qualified name, start, end, overlap) for each function, most-overlapping first."""
    if is_node_source(path):
        return node_functions(ws, path, hot_lines)
    try:
        tree = ast.parse((ws / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return []
    found: list[tuple[str, int, int, int]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                end = child.end_lineno or child.lineno
                overlap = sum(1 for n in hot_lines if child.lineno <= n <= end)
                found.append((f"{prefix}{child.name}", child.lineno, end, overlap))
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")

    visit(tree, "")
    return sorted(found, key=lambda f: (-f[3], f[1]))


def _locations(
    ws: Path,
    ranked: list[str],
    scores: dict[str, tuple[int, list[str]]],
    hot: dict[str, set[int]],
    limit: int = TOP_FILES,
) -> list[Location]:
    out: list[Location] = []
    for path in ranked[:limit]:
        score, reasons = scores[path]
        fns = functions(ws, path, hot.get(path, set()))
        best = next((f for f in fns if f[3] > 0), None)
        start, end = (best[1], best[2]) if best else (1, 1)
        out.append(
            Location(
                file=path,
                function=best[0] if best else None,
                start_line=start,
                end_line=end,
                score=score,
                reasons=tuple(reasons),
            )
        )
    return out


MAX_CALLER_FILES = 3


def callers(ws: Path, located: list[Location]) -> list[Location]:
    """Non-test source files that call a localized function (``name(``), at most 3. They become
    editable so the root cause can be fixed once, in shared code, with every call site in view."""
    names = {loc.function.rsplit(".", 1)[-1] for loc in located if loc.function}
    taken = {loc.file for loc in located}
    found: list[Location] = []
    for rel in iter_sources(ws):
        path = ws / rel
        if rel in taken or is_test_path(rel):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for name in sorted(names):
            hit = next(
                (
                    i
                    for i, ln in enumerate(lines, 1)
                    if f"{name}(" in ln
                    and not ln.lstrip().startswith(
                        ("def ", "async def ", "#", "function ", "export function ", "//")
                    )
                ),
                None,
            )
            if hit is None:
                continue
            fn = next((f for f in functions(ws, rel, {hit}) if f[3] > 0), None)
            start, end = (fn[1], fn[2]) if fn else (hit, hit)
            found.append(
                Location(
                    file=rel,
                    function=fn[0] if fn else None,
                    start_line=start,
                    end_line=end,
                    score=0,
                    reasons=(f"caller_of:{name}",),
                )
            )
            break
        if len(found) >= MAX_CALLER_FILES:
            break
    return found


def _cost(trace: RunTrace, purpose: str) -> Callable[[LLMResponse], Awaitable[None]]:
    """Trace one model call (``llm_call``) so the cost ledger sees every token and dollar."""

    async def emit(reply: LLMResponse) -> None:
        await trace.emit(
            "llm_call",
            "agent",
            {
                "purpose": purpose,
                "model": reply.model,
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "usd": reply.usd,
                "replayed": reply.replayed,
                "mode": "replay" if reply.replayed else "live",
                "cassette_key": reply.request_key,
                "truncated": reply.truncated,
            },
        )

    return emit


async def _llm_rank(
    deps: Deps, trace: RunTrace, tied: list[str], failing: list[str]
) -> list[str] | None:
    prompt = json.dumps({"failing_tests": failing, "candidates": tied}, indent=2)
    request = LLMRequest(
        tier=Tier.STRONG,
        system=RANK_SYSTEM,
        prompt=prompt,
        max_tokens=4000,
        purpose="localize rank",
    )
    try:
        reply = await deps.llm.complete(request)
        await _cost(trace, request.purpose)(reply)
        text = reply.text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        ranking = _Ranking.model_validate_json(text).ranking
    except (LLMError, ValidationError, ValueError) as exc:
        await trace.emit("localize_llm_fallback", "agent", {"error": type(exc).__name__})
        return None
    valid = [p for p in dict.fromkeys(ranking) if p in tied]
    await trace.emit(
        "localize_llm_ranked", "agent", {"ranking": valid, "ignored": len(ranking) - len(valid)}
    )
    return valid + [p for p in tied if p not in valid]


async def _description_hints(
    state: RunState, deps: Deps, trace: RunTrace, ws: Path
) -> DescriptionHints | None:
    """Quarantined reader over the PR title/body: validated paths and test IDs only."""
    if not (state.pr_title or state.pr_body):
        return None
    known = set(state.failing_test_ids) | set(state.head_passed)
    hints = await read_description(
        deps.llm, state.pr_title, state.pr_body, ws, known, on_reply=_cost(trace, "quarantine read")
    )
    if hints is None:
        await trace.emit("quarantine_read_skipped", "agent", {"reason": "reader unavailable"})
        return None
    await trace.emit(
        "quarantine_read",
        "agent",
        {"files": list(hints.files), "test_ids": list(hints.test_ids), "dropped": hints.dropped},
    )
    return hints


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    if state.workspace is None or state.head_report_json is None or state.facts is None:
        return {"outcome": Outcome.REVIEW_ONLY, "detail": "localize: nothing reproduced"}
    ws = Path(state.workspace)
    hot = changed_lines(state.diff or "")
    frames = failure_frames(state.head_report_json, set(state.failing_test_ids))
    for test_frames in frames.values():
        for frame in test_frames:
            hot.setdefault(frame.path, set()).add(frame.lineno)
    scores = score_files(ws, set(state.facts.files), frames, state.failing_test_ids)
    hints = await _description_hints(state, deps, trace, ws)
    for path in hints.files if hints else ():
        if is_source(path) and not is_test_path(path):
            score, reasons = scores.get(path, (0, []))
            scores[path] = (score + SCORE_DESCRIBED, [*reasons, "mentioned_in_description"])
    if not scores:
        await trace.emit("localized", "agent", {"top": [], "method": "none"})
        return {
            "outcome": Outcome.REVIEW_ONLY,
            "detail": "could not localize a non-test source file for the failing tests",
        }
    ranked = sorted(scores, key=lambda p: (-scores[p][0], p))
    top = scores[ranked[0]][0]
    tied = [p for p in ranked if scores[p][0] == top]
    method = "code"
    if len(tied) > 1:
        reordered = await _llm_rank(deps, trace, tied, state.failing_test_ids)
        if reordered is not None:
            ranked = reordered + [p for p in ranked if p not in reordered]
            method = "code+llm_tiebreak"
    locations = _locations(ws, ranked, scores, hot, LARGE_TOP_FILES if state.large else TOP_FILES)
    locations += callers(ws, locations)
    await trace.emit(
        "localized",
        "agent",
        {"method": method, "top": [loc.model_dump(mode="json") for loc in locations]},
    )
    update: dict[str, Any] = {"localization": locations, "description_hints": hints}
    if state.large:
        failing_ids = state.failing_test_ids
        clusters = cluster_failures(
            failing_ids,
            frames,
            locations,
            max_clusters=deps.settings.large_pr_max_clusters,
            imports={
                tf: imported_files(ws, tf) for tf in {t.split("::", 1)[0] for t in failing_ids}
            },
        )
        await trace.emit(
            "clusters",
            "agent",
            {"clusters": [{"tests": len(c.tests), "files": list(c.files)} for c in clusters]},
        )
        update["clusters"] = clusters
    return update
