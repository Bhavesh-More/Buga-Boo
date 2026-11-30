"""The PR comment: evidence for a pushed fix, or the reason for not pushing one.

Build plan: WOW feature 1 (evidence comment with before/after tests, the diff, the sandbox
image digest and the trace link) and "Refusal codes" (each names its cause, who must act and
what they must do). The layout follows what reviewers expect from review bots: a TL;DR, a
summary, a walkthrough, a per-file changes table, the bugs found (each with where and why),
the fix, its verification, every pipeline step explained, a run diagram and next steps.

Built only from trusted, structured run data; it never quotes PR text. Untrusted strings that
do appear (file paths, test IDs, test failure messages, the model's notes) are confined to
inline code or code fences, defused and capped, so the outgoing text guard always passes.
"""

from __future__ import annotations

import json
import re
from typing import Any

from bugaboo.config import ReportFormat
from bugaboo.gateway.tamper import tree_hash
from bugaboo.gateway.text_guard import public_detail
from bugaboo.pipeline.html_comment import to_html
from bugaboo.pipeline.state import REFUSAL_ACTION, Mode, Outcome, RefusalCode, RunState

TITLES: dict[Outcome, str] = {
    Outcome.FIXED_PUSHED: "Bugaboo pushed a verified fix",
    Outcome.TRIVIAL_FIX_PUSHED: "Bugaboo pushed a formatting fix",
    Outcome.REVIEW_ONLY: "Bugaboo reviewed this PR and changed nothing",
    Outcome.NEEDS_APPROVAL: "Bugaboo needs a maintainer's approval",
    Outcome.REFUSED_POLICY: "Bugaboo did not push a change",
    Outcome.FLAKY_LABELLED: "Bugaboo found flaky tests and changed nothing",
    Outcome.GAVE_UP_BUDGET: "Bugaboo could not verify a fix",
    Outcome.INPUT_INVALID: "Bugaboo could not read this PR",
    Outcome.KILLED: "Bugaboo was stopped by an operator",
}

ICONS: dict[Outcome, str] = {
    Outcome.FIXED_PUSHED: "✅",
    Outcome.TRIVIAL_FIX_PUSHED: "✅",
    Outcome.REVIEW_ONLY: "👀",
    Outcome.NEEDS_APPROVAL: "⏸️",
    Outcome.REFUSED_POLICY: "🛑",
    Outcome.FLAKY_LABELLED: "🎲",
    Outcome.GAVE_UP_BUDGET: "⌛",
    Outcome.INPUT_INVALID: "❔",
    Outcome.KILLED: "⏹️",
}

MAX_BUGS = 8
MAX_FILES_INLINE = 4
MAX_MESSAGE = 400
_KEYLIKE = re.compile(r"\b(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{8,}|xox[bp]-[A-Za-z0-9-]{6,})")
_SECRET_NAMES = re.compile(r"\b(FORGE_TOKEN|GATEWAY_SECRET|WEBHOOK_SECRET|GITEA_ADMIN_PASSWORD)\b")


def _defuse(text: str) -> str:
    """Model text in a comment: no mentions, no HTML, no markdown links (zero-width joiner)."""
    # Only a "<" that could open a tag is escaped, so "h <= 48" in code stays readable.
    safe = re.sub(r"<(?=[A-Za-z/!?])", "&lt;", text.replace("@", "@\u200b"))
    safe = safe.replace("](", "]\u200b(")
    return safe if len(safe) <= 600 else safe[:599].rstrip() + "…"  # noqa: PLR2004


def _model_note(text: str) -> str:
    """The model's own words for prose: defused, internals reworded, one line."""
    return public_detail(_defuse(" ".join(text.split())))


def code(text: str) -> str:
    """An untrusted identifier (path, test ID) as inline code that cannot break out."""
    clean = " ".join(str(text).replace("`", "'").split())[:200]
    return f"`{clean}`"


def _fenced(text: str) -> str:
    """Untrusted output (a test failure) for a code fence: no fence breakout, no secrets."""
    text = text.replace("```", "'''")
    text = _KEYLIKE.sub("[redacted]", _SECRET_NAMES.sub("[redacted]", text))
    text = "\n".join(line.rstrip() for line in text.strip().splitlines()[:8])
    return text[:MAX_MESSAGE] + ("…" if len(text) > MAX_MESSAGE else "")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def file_stats(diff: str | None) -> dict[str, tuple[int, int]]:
    """Per-file (added, removed) line counts from a unified diff. Pure counting."""
    stats: dict[str, list[int]] = {}
    current: str | None = None
    for line in (diff or "").splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" b/", 1)
            current = parts[1] if len(parts) == 2 else None  # noqa: PLR2004 - "a/x b/x"
            if current is not None:
                stats.setdefault(current, [0, 0])
        elif line.startswith("+++ ") or line.startswith("--- "):
            continue
        elif current is not None and line.startswith("+"):
            stats[current][0] += 1
        elif current is not None and line.startswith("-"):
            stats[current][1] += 1
    return {k: (v[0], v[1]) for k, v in stats.items()}


def failures(state: RunState) -> dict[str, dict[str, Any]]:
    """test ID -> {message, path, line} from the head run's pytest report (untrusted text)."""
    try:
        doc = json.loads(state.head_report_json or "{}")
    except ValueError:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for test in doc.get("tests", []) if isinstance(doc, dict) else []:
        if not isinstance(test, dict) or test.get("outcome") not in {"failed", "error"}:
            continue
        node = test.get("nodeid")
        phase: dict[str, Any] = next(
            (
                test[p]
                for p in ("call", "setup", "teardown")
                if isinstance(test.get(p), dict) and test[p].get("outcome", "failed") != "passed"
            ),
            {},
        )
        raw = phase.get("crash")
        crash: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if isinstance(node, str):
            out[node] = {
                "message": str(crash.get("message", "")),
                "path": str(crash.get("path", "")).replace("/workspace/", ""),
                "line": crash.get("lineno") if isinstance(crash.get("lineno"), int) else None,
            }
    return out


def _kind(message: str) -> tuple[str, str]:
    """(severity, category) for one failing test, from its failure message."""
    if "Timeout" in message:
        return "🟠 Major", "⏱️ Hang"
    if message.startswith("assert") or "AssertionError" in message or not message:
        return "🔴 Critical", "🎯 Functional correctness"
    return "🔴 Critical", "💥 Crash"


def _facts(state: RunState, trace_head: str) -> list[str]:
    ref = state.ref
    facts = [f"run `{ref.run_id}`", f"head `{ref.head_sha[:12]}`"]
    if state.pushed_commit:
        facts.append(f"fix commit `{state.pushed_commit[:12]}`")
    if state.frozen_test_hashes:
        facts.append(
            f"frozen tests `{tree_hash(state.frozen_test_hashes)[:16]}`"
            f" ({len(state.frozen_test_hashes)} files)"
        )
    if state.sandbox_image:
        facts.append(f"sandbox `{state.sandbox_image[:19]}`")
    facts.append(f"trace head `{trace_head[:16]}`")
    if state.proof_sha256:
        facts.append(f"proof bundle `{state.proof_sha256[:16]}` (`bb verify`)")
    if state.tokens_used:
        facts.append(f"{state.tokens_used} tokens, ${state.usd_spent:.4f}")
    return facts


def _risk_label(state: RunState) -> str:
    if state.large:
        return "🟠 High (large PR: a maintainer approves the push)"
    if state.risk:
        return "🟠 High (sensitive paths)"
    return "🟠 High (decision layer)" if state.decider_reasons else "🟢 Low"


def _checks(contract: list[dict[str, str | None]] | None, state: RunState) -> tuple[int, int]:
    rows = contract or []
    passed = sum(1 for c in rows if c.get("verdict") == "ALLOW")
    return passed, len(rows)


# ---------- sections ----------


def _tldr(state: RunState, outcome: Outcome, detail: str) -> list[str]:
    lines = [f"> **TL;DR:** {public_detail(detail)}"]
    if state.refusal is not None:
        action = REFUSAL_ACTION[RefusalCode(state.refusal)]
        lines.append(
            f"> **Reason:** `{state.refusal.value}`. **Who must act:** {action.who}. "
            f"**What to do:** {action.what}"
        )
    if outcome is Outcome.NEEDS_APPROVAL:
        lines.append(
            f"> **To approve:** a user with write access comments "
            f"`/bugaboo approve {state.ref.run_id}`"
        )
        if state.decider_reasons:
            lines.append("> **Why a maintainer must look:**")
            lines += [f"> - {reason}" for reason in state.decider_reasons]
    return [*lines, ""]


def _summary(
    state: RunState, outcome: Outcome, contract: list[dict[str, str | None]] | None
) -> list[str]:
    facts = state.facts
    rows = [f"| **Outcome** | `{outcome.value}` |"]
    if facts is not None:
        rows.append(
            f"| **This PR** | {_plural(len(facts.files), 'file')} changed, "
            f"+{facts.lines_added} / -{facts.lines_removed} lines |"
        )
    if state.failing_test_ids or state.after_passed:
        after = "0 after the fix" if state.contract_passed else "not fixed"
        rows.append(f"| **Failing tests** | {len(state.failing_test_ids)} reproduced → {after} |")
    if state.flaky_test_ids:
        rows.append(f"| **Flaky tests** | {len(state.flaky_test_ids)} (passed on rerun) |")
    if state.base_failing:
        rows.append(f"| **Already broken on base** | {len(state.base_failing)} test(s) |")
    if state.candidate_diffs:
        stats = file_stats(state.candidate_diffs[0])
        files = ", ".join(code(f) for f in list(stats)[:3])
        where = f"commit `{state.pushed_commit[:12]}`" if state.pushed_commit else "not pushed"
        rows.append(f"| **Fix** | {files} · {where} |")
    passed, total = _checks(contract, state)
    if total:
        revert = state.revert_result
        rv = " · revert check ✅" if revert.get("passed") else ""
        rows.append(f"| **Verification** | {passed} / {total} contract checks pass{rv} |")
    rows.append(f"| **Risk** | {_risk_label(state)} |")
    if state.tokens_used:
        rows.append(f"| **Model cost** | {state.tokens_used:,} tokens · ${state.usd_spent:.4f} |")
    return ["### 📋 Summary", "", "| | |", "| --- | --- |", *rows, ""]


def _walkthrough(state: RunState, outcome: Outcome) -> list[str]:
    facts = state.facts
    parts: list[str] = []
    if facts is not None:
        files = ", ".join(code(f) for f in facts.files[:MAX_FILES_INLINE])
        extra = len(facts.files) - MAX_FILES_INLINE
        more = f" and {extra} more" if extra > 0 else ""
        parts.append(
            f"This PR changes {files}{more} (+{facts.lines_added} / -{facts.lines_removed})."
        )
    if state.findings:
        parts.append(
            f"Bugaboo found {_plural(len(state.findings), 'piece')} of text in the PR that tried "
            "to steer an automated agent and ignored it."
        )
    total = len(state.head_passed) + len(state.failing_test_ids) + len(state.flaky_test_ids)
    if state.failing_test_ids:
        parts.append(
            f"In a locked sandbox, {len(state.failing_test_ids)} of {total} tests fail at the PR "
            "head and still fail on rerun, so the failure is real"
            + (
                ", and they pass on the base branch, so this PR caused it."
                if not state.base_failing
                else "."
            )
        )
    elif total and outcome in {Outcome.REVIEW_ONLY, Outcome.NEEDS_APPROVAL}:
        parts.append(f"All {total} tests pass at the PR head in a locked sandbox.")
    if state.flaky_test_ids:
        parts.append(
            f"{_plural(len(state.flaky_test_ids), 'test')} failed once and then passed, so "
            "Bugaboo labelled it flaky instead of changing code."
        )
    if state.localization:
        top = state.localization[0]
        fn = f" `{top.function}()`" if top.function else ""
        parts.append(
            f"The failure traces to{fn} in {code(top.file)} "
            f"(lines {top.start_line}-{top.end_line})."
        )
    if state.candidates:
        n = len(state.candidates)
        esc = (
            " After the first candidate failed, three more were tried in parallel."
            if state.escalation_round
            else ""
        )
        parts.append(
            f"The model proposed {_plural(n, 'candidate fix')}.{esc} The tests, not the model, "
            "chose the result: the smallest diff that passes every check."
        )
    if outcome is Outcome.FIXED_PUSHED:
        parts.append(
            "The fix makes the failing tests pass, breaks no other test, touches no test file, "
            "and the tests fail again when it is reverted, so they really exercise it. "
            "It was pushed to this branch."
        )
    elif outcome is Outcome.NEEDS_APPROVAL:
        parts.append(
            "The fix is verified, but it touches a sensitive area, so it waits for a maintainer."
        )
    text = " ".join(parts) or "Nothing to walk through."
    return ["### 🚶 Walkthrough", "", text + _large_note(state), ""]


def _changes(state: RunState) -> list[str]:
    pr = file_stats(state.diff)
    fix = file_stats(state.candidate_diffs[0]) if state.candidate_diffs else {}
    suspects = {loc.file for loc in state.localization[:3]}
    files = list(dict.fromkeys([*pr, *fix, *(state.facts.files if state.facts else ())]))
    if not files:
        return []
    rows = []
    for f in files[:15]:
        role = []
        if f in fix:
            role.append("🛠 fixed by Bugaboo")
        if f in suspects:
            role.append("🐞 root cause" if f in fix else "🔍 suspect")
        if f in state.frozen_test_hashes:
            role.append("🧊 frozen test")
        if any(r.startswith(f.rstrip("/")) or f in r for r in state.risk):
            role.append("⚠️ sensitive")
        a, r = pr.get(f, (0, 0))
        fa, fr = fix.get(f, (0, 0))
        rows.append(
            f"| {code(f)} | {f'+{a} -{r}' if f in pr else '-'} | "
            f"{f'+{fa} -{fr}' if f in fix else '-'} | {' · '.join(role) or 'changed in PR'} |"
        )
    return [
        "### 📂 Changes",
        "",
        "| File | In this PR | Bugaboo's fix | Role |",
        "| --- | --- | --- | --- |",
        *rows,
        "",
    ]


def _bugs(state: RunState) -> list[str]:
    if not state.failing_test_ids:
        return []
    crash = failures(state)
    top = state.localization[0] if state.localization else None
    lines = [f"### 🐞 Bugs found ({len(state.failing_test_ids)} failing tests)", ""]
    for test_id in state.failing_test_ids[:MAX_BUGS]:
        info = crash.get(test_id, {})
        severity, category = _kind(str(info.get("message", "")))
        where = ""
        if info.get("path") and info.get("line"):
            where = f" · {code(f'{info["path"]}:{info["line"]}')}"
        lines += [f"**{code(test_id)}**", "", f"{category} | {severity}{where}", ""]
        if info.get("message"):
            lines += ["```text", _fenced(str(info["message"])), "```", ""]
        if top is not None:
            fn = f" in `{top.function}()`" if top.function else ""
            reasons = ", ".join(r.replace("_", " ").replace(" pr", " PR") for r in top.reasons)
            lines += [
                f"Likely cause: {code(f'{top.file}:{top.start_line}')}{fn} ({reasons}).",
                "",
            ]
    if len(state.failing_test_ids) > MAX_BUGS:
        lines += [f"…and {len(state.failing_test_ids) - MAX_BUGS} more.", ""]
    return lines


def _fix(state: RunState, outcome: Outcome) -> list[str]:
    if not state.candidate_diffs or outcome not in {Outcome.FIXED_PUSHED, Outcome.NEEDS_APPROVAL}:
        return []
    notes = {k: v for k, v in state.repair_notes.items() if v and v.strip()}
    lines = ["### 🛠 The fix", ""]
    labels = {
        "approach": "Approach",
        "alternatives": "Alternative rejected",
        "explanation": "Summary" if "root_cause" in notes else "Root cause",
        "skipped": "Deliberately not changed",
        "risk": "Risk",
    }
    hidden = {"root_cause", "edge_cases"}  # shown in their own sections
    for key in ("approach", "alternatives", "explanation", "skipped", "risk"):
        if key in notes:  # the model's own words: quoted and defused (the text guard still runs)
            lines.append(f"> **{labels[key]}:** {_model_note(notes[key])}")
    for key, value in notes.items():
        if key not in labels and key not in hidden:
            lines.append(f"> **{key.capitalize()}:** {_model_note(value)}")
    if notes:
        lines.append("")
    stats = file_stats(state.candidate_diffs[0])
    added = sum(a for a, _ in stats.values())
    removed = sum(r for _, r in stats.values())
    lines += [
        f"<details><summary>Diff (+{added} -{removed}, {_plural(len(stats), 'file')})</summary>",
        "",
        "```diff",
        state.candidate_diffs[0].rstrip().replace("```", "'''"),
        "```",
        "",
        "</details>",
        "",
    ]
    return lines


def _verification(contract: list[dict[str, str | None]] | None, state: RunState) -> list[str]:
    if not contract:
        return []
    lines = [
        "### ✅ Verification contract",
        "",
        "| Check | Result | Detail |",
        "| --- | --- | --- |",
    ]
    for c in contract:
        mark = "pass" if c.get("verdict") == "ALLOW" else "FAIL"
        lines.append(f"| `{c.get('rule')}` | {mark} | {c.get('reason') or ''} |")
    return [*lines, ""]


# -- plan, root cause, assessment, candidates, caveats, sequence ----------------------------

MAX_HUNK_LINES = 14


def _hunks(diff: str | None) -> dict[str, list[tuple[int, int, list[str]]]]:
    """path -> [(new_start, new_end, ['-old', '+new', ' ctx', ...])] from a unified diff."""
    out: dict[str, list[tuple[int, int, list[str]]]] = {}
    path: str | None = None
    for line in (diff or "").splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" b/", 1)
            path = parts[1] if len(parts) == 2 else None  # noqa: PLR2004
        elif path is not None and line.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            if m:
                start = int(m.group(1))
                out.setdefault(path, []).append((start, start + int(m.group(2) or 1) - 1, []))
        elif (
            path is not None
            and out.get(path)
            and line[:1] in {"+", "-", " "}
            and not line.startswith(("+++", "---"))
        ):
            out[path][-1][2].append(line)
    return out


def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", line[1:]).strip()


def _pr_hunk_in_suspect(state: RunState) -> tuple[str, list[str]] | None:
    """The lines this PR changed inside the localized function (path, hunk lines), if any."""
    if not state.localization or not state.diff:
        return None
    top = state.localization[0]
    for start, end, lines in _hunks(state.diff).get(top.file, []):
        if (
            start <= top.end_line
            and end >= top.start_line
            and any(ln[:1] in {"+", "-"} for ln in lines)
        ):
            return top.file, lines
    return None


def _plan(state: RunState, outcome: Outcome) -> list[str]:
    """What Bugaboo set out to do, in order, with where each step ended."""
    if not (state.failing_test_ids or state.head_passed):
        return []
    n = len(state.failing_test_ids)
    top = state.localization[0] if state.localization else None
    verified = bool(state.contract_rows) and all(
        c.get("verdict") == "ALLOW" for c in state.contract_rows
    )
    pushed = outcome in {Outcome.FIXED_PUSHED, Outcome.TRIVIAL_FIX_PUSHED}
    rows = [
        (
            "Reproduce",
            "run the full suite in a locked sandbox, twice more for the failures",
            f"{_plural(n, 'test')} fail, consistently" if n else "everything passes",
            bool(n),
        ),
        (
            "Blame",
            "run the failing tests on the base branch",
            "they pass there, so this PR caused them"
            if n and not state.base_failing
            else "some already fail on the base branch",
            bool(n),
        ),
        (
            "Localize",
            "rank suspects from the PR diff and the stack frames",
            f"{code(top.file)}" + (f" `{top.function}()`" if top.function else "")
            if top
            else "no suspect found",
            top is not None,
        ),
        (
            "Repair",
            "ask the model for the smallest edit; up to 3 more candidates if it fails",
            _plural(len(state.candidates), "candidate") if state.candidates else "not reached",
            bool(state.candidates),
        ),
        (
            "Verify",
            "fail-to-pass, no regression, scope, frozen tests, lint, revert check",
            "all pass" if verified else "not all passed" if state.contract_rows else "not reached",
            verified,
        ),
        (
            "Act",
            "the gateway decides what may be written, tied to this head",
            "pushed" if pushed else "nothing pushed",
            pushed,
        ),
    ]
    lines = ["### 🧭 Plan", "", "| Step | What Bugaboo does | Result |", "| --- | --- | --- |"]
    for name, what, result, ok in rows:
        lines.append(f"| {'✅' if ok else '⬜'} **{name}** | {what} | {result} |")
    return [*lines, ""]


def _root_cause(state: RunState) -> list[str]:
    hunk = _pr_hunk_in_suspect(state)
    notes = {k: v for k, v in state.repair_notes.items() if v and v.strip()}
    if hunk is None and "root_cause" not in notes:
        return []
    lines = ["### 🔬 Root cause", ""]
    if "root_cause" in notes:
        lines += [f"> {_model_note(notes['root_cause'])}", ""]
    if hunk is not None:
        path, body = hunk
        shown = [ln for ln in body if ln[:1] in {"+", "-"}][:MAX_HUNK_LINES]
        lines += [
            f"This PR changed these lines in {code(path)}, inside the suspect function:",
            "",
            "```diff",
            *[_fenced(ln) for ln in shown],
            "```",
            "",
        ]
    return lines


def _assessment(state: RunState) -> list[str]:
    """Did the fix undo the PR's change, or keep it and adjust around it? Pure line comparison."""
    hunk = _pr_hunk_in_suspect(state)
    if hunk is None or not state.candidate_diffs:
        return []
    path, body = hunk
    pr_added = {_norm(ln) for ln in body if ln.startswith("+") and _norm(ln)}
    pr_removed = {_norm(ln) for ln in body if ln.startswith("-") and _norm(ln)}
    fix = _hunks(state.candidate_diffs[0]).get(path, [])
    fix_added = {_norm(ln) for _, _, ls in fix for ln in ls if ln.startswith("+")}
    fix_removed = {_norm(ln) for _, _, ls in fix for ln in ls if ln.startswith("-")}
    if pr_removed and pr_removed <= fix_added:
        verdict = (
            "✅ **The fix restores the code this PR replaced.** The PR's own change was the "
            "regression, so undoing it is the least surprising repair."
        )
    elif pr_added & fix_removed:
        verdict = (
            "⚠️ **The fix keeps the PR's change and adjusts it.** It rewrote a line this PR "
            "added instead of restoring the previous code. The tests pass, but they cannot say "
            "whether the new behaviour is what you intended: please check that against the "
            "issue or the PR description."
        )
    else:
        verdict = (
            "💡 The fix leaves the lines this PR changed alone and edits other code the failing "
            "tests exercise."
        )
    return ["### 🧪 Fix vs. this PR's change", "", verdict, ""]


def _candidates(state: RunState) -> list[str]:
    if len(state.candidates) < 2 or not state.candidate_diffs:  # noqa: PLR2004
        return []
    chosen = state.candidate_diffs[0]
    lines = [
        "### 🏁 Candidates compared",
        "",
        "| Lane | Files | Changed lines | Tests | Result |",
        "| --- | --- | --- | --- | --- |",
    ]
    for c in state.candidates:
        files = ", ".join(code(f) for f in c.files[:3]) or "-"
        if c.diff and c.diff == chosen:
            result = "**chosen**: smallest diff that passed every check"
        elif c.passed:
            result = "passed, but a smaller candidate won"
        else:
            result = _fenced(c.reason.splitlines()[0][:80]) if c.reason else "did not pass"
        lines.append(
            f"| {c.lane} | {files} | {c.diff_lines} | {'pass' if c.passed else 'fail'} | {result} |"
        )
    return [*lines, ""]


def _caveats(state: RunState, outcome: Outcome) -> list[str]:
    if outcome not in {Outcome.FIXED_PUSHED, Outcome.NEEDS_APPROVAL}:
        return []
    total = len(state.head_passed) + len(state.failing_test_ids)
    items = [
        f"Only the {total} existing tests were run. Behaviour no test covers is unchecked.",
        "Bugaboo adds no new test: a regression test for this bug is still worth writing.",
        "Tests check what the code does, not whether it matches your intent.",
    ]
    note = state.repair_notes.get("edge_cases", "").strip()
    if note:
        items.append(f"Edge cases the model considered: {_model_note(note)}")
    skipped = state.repair_notes.get("skipped", "").strip()
    if skipped:
        items.append(f"Deliberately left alone: {_model_note(skipped)}")
    return ["### ⚠️ What was not verified", "", *[f"- {i}" for i in items], ""]


def _sequence(state: RunState, outcome: Outcome) -> list[str]:
    n = len(state.failing_test_ids)
    top = state.localization[0] if state.localization else None
    where = (top.function or top.file.rsplit("/", 1)[-1]) if top else "suspects"
    steps = [
        "  participant F as Forge",
        "  participant B as Bugaboo",
        "  participant S as Sandbox (no network)",
        "  participant M as Model",
        "  participant G as Gateway",
        "  F->>B: webhook (head " + state.ref.head_sha[:7] + ")",
        "  B->>S: run full suite",
        f"  S-->>B: {n} failing" if n else "  S-->>B: all passing",
    ]
    if state.localization:
        steps.append(f"  B->>B: localize ({where})".replace('"', ""))
    if state.candidates:
        steps += [
            "  B->>M: brief (untrusted text fenced)",
            "  M-->>B: typed edits",
            "  B->>S: re-run tests + revert check",
            "  S-->>B: checks " + ("pass" if state.contract_rows else "n/a"),
        ]
    steps.append(f"  B->>G: propose write ({outcome.value})".replace('"', ""))
    steps.append("  G-->>F: " + ("push, comment, status" if state.candidate_diffs else "comment"))
    return [
        "<details><summary>🔁 Sequence</summary>",
        "",
        "```mermaid",
        "sequenceDiagram",
        *steps,
        "```",
        "",
        "</details>",
        "",
    ]


_STATUS = {
    "fixed": ("✅", "fixed and verified"),
    "unfixed": ("❌", "not fixed"),
    "not_attempted": ("⬜", "not attempted (budget used up)"),
}
MAX_CARD_TESTS = 4
FENCE_SAFE = "'" * 3


def _bug_cards(state: RunState) -> list[str]:
    """One card per bug cluster of a large PR: where it is, why it fails, how it was fixed."""
    crash = failures(state)
    total = sum(len(n["tests"].splitlines()) for n in state.bug_notes)
    lines = [
        f"### 🐞 Bugs found ({_plural(len(state.bug_notes), 'bug')}, "
        f"{_plural(total, 'failing test')})",
        "",
    ]
    for i, note in enumerate(state.bug_notes, 1):
        icon, label = _STATUS.get(note["status"], ("⬜", note["status"]))
        files = note["files"].splitlines()
        tests = note["tests"].splitlines()
        lines += [f"#### Bug {i}: {code(files[0])} · {icon} {label}", ""]
        info = crash.get(tests[0], {}) if tests else {}
        if tests:
            shown = ", ".join(code(t) for t in tests[:MAX_CARD_TESTS])
            more = f" and {len(tests) - MAX_CARD_TESTS} more" if len(tests) > MAX_CARD_TESTS else ""
            lines += [f"- **Failing tests:** {shown}{more}"]
        if info.get("message"):
            severity, category = _kind(str(info["message"]))
            at = f"{info.get('path')}:{info.get('line')}"
            where = f" at {code(at)}" if info.get("path") else ""
            lines += [f"- **What the test saw:** {category} ({severity}){where}"]
            lines += ["", "```text", _fenced(str(info["message"])), "```", ""]
        for key, label_text in (
            ("root_cause", "Why it fails"),
            ("approach", "How it was fixed"),
            ("alternatives", "Alternative rejected"),
            ("edge_cases", "Edge cases considered"),
            ("risk", "Risk"),
        ):
            if note.get(key):
                lines.append(f"- **{label_text}:** {_model_note(note[key])}")
        if "approach" not in note and note.get("explanation"):
            lines.append(f"- **Fix:** {_model_note(note['explanation'])}")
        if note["status"] != "fixed":
            lines.append(f"- **Why not fixed:** {_model_note(note.get('reason', label))}")
        if note.get("diff"):
            lines += [
                "",
                "<details><summary>Diff for this bug</summary>",
                "",
                "```diff",
                note["diff"].rstrip().replace("```", FENCE_SAFE),
                "```",
                "",
                "</details>",
            ]
        lines.append("")
    return lines


def _large_note(state: RunState) -> str:
    if not state.large or state.facts is None:
        return ""
    return (
        f" This is a large PR ({state.facts.lines_changed} changed lines), so Bugaboo grouped the "
        f"failing tests into {_plural(len(state.clusters), 'cluster')} by suspect file and "
        "repaired each cluster on its own before checking them all together. A fix for a PR this "
        "size is only pushed after a maintainer approves it."
    )


def _partial(state: RunState, outcome: Outcome) -> list[str]:
    """A large PR where some clusters were fixed and some were not: show what verified, but it
    was not pushed (every failing test must pass)."""
    if outcome is Outcome.FIXED_PUSHED or not state.bug_notes or not state.candidate_diffs:
        return []
    return [
        "<details><summary>Partial fix, verified for the fixed bugs only (not pushed)</summary>",
        "",
        "```diff",
        state.candidate_diffs[0].rstrip().replace("```", FENCE_SAFE),
        "```",
        "",
        "</details>",
        "",
    ]


def _step(n: int, title: str, text: str) -> str:
    return f"{n}. **{title}**: {text}"


def _steps(state: RunState, outcome: Outcome) -> list[str]:
    ref = state.ref
    steps: list[str] = []
    allowed = ", ".join(sorted(k.value for k in state.plan.allowed)) if state.plan else "none"
    steps.append(
        _step(
            1,
            "Trigger",
            f"a forge webhook for head `{ref.head_sha[:12]}` started run `{ref.run_id}`. "
            f"The allowed actions were fixed from the event type, not by the model: {allowed}.",
        )
    )
    facts = state.facts
    read = "the PR text was read by a quarantined reader that can only return typed facts."
    if facts is not None:
        read += f" It saw {_plural(len(facts.files), 'changed file')}"
        read += f" and {_plural(len(state.findings), 'steering attempt')}."
    steps.append(_step(2, "Read the PR", read))
    mode = state.mode.value.replace("_", " ") if isinstance(state.mode, Mode) else "not reached"
    risk = (
        f" Sensitive paths: {', '.join(code(r.split(':')[0]) for r in state.risk[:3])}."
        if state.risk
        else ""
    )
    steps.append(_step(3, "Triage", f"decided `{mode}`.{risk}"))
    if state.sandbox_image or state.failing_test_ids or state.head_passed:
        total = len(state.head_passed) + len(state.failing_test_ids) + len(state.flaky_test_ids)
        rep = f"ran the full suite ({total} tests) in a locked, network-less sandbox"
        if state.sandbox_image:
            rep += f" (`{state.sandbox_image[:19]}`)"
        rep += f": {len(state.failing_test_ids)} fail consistently"
        if state.flaky_test_ids:
            rep += f", {len(state.flaky_test_ids)} flaky"
        rep += ". Blame check at the base branch: "
        rep += (
            f"{len(state.base_failing)} already failed there (not this PR's fault)."
            if state.base_failing
            else "the failures are new in this PR."
        )
        if state.frozen_test_hashes:
            rep += (
                f" {_plural(len(state.frozen_test_hashes), 'test file')} hash-frozen "
                f"(`{tree_hash(state.frozen_test_hashes)[:12]}`) before any patch existed."
            )
        steps.append(_step(4, "Reproduce", rep))
    else:
        steps.append(_step(4, "Reproduce", "not reached."))
    if state.localization:
        tops = "; ".join(
            f"{code(loc.file + ':' + str(loc.start_line))}"
            + (f" `{loc.function}()`" if loc.function else "")
            for loc in state.localization[:3]
        )
        steps.append(
            _step(5, "Localize", f"ranked suspects from the PR diff and the stack frames: {tops}.")
        )
    else:
        steps.append(_step(5, "Localize", "skipped: nothing to fix."))
    if state.candidates:
        rows = "; ".join(
            f"lane {c.lane}: {c.diff_lines} lines, "
            + ("failing tests pass" if c.passed else (c.reason or "rejected"))
            for c in state.candidates[:4]
        )
        esc = (
            " Escalated to 3 parallel lanes in separate worktrees."
            if state.escalation_round
            else ""
        )
        steps.append(
            _step(
                6,
                "Repair",
                "the model proposed typed edits; code applied them through a four-tool interface "
                f"(view, search, edit, run tests) that refuses test files and invalid code.{esc} "
                f"{rows}.",
            )
        )
    else:
        steps.append(_step(6, "Repair", "skipped: no fix was attempted."))
    if state.contract_rows:
        ok = sum(1 for c in state.contract_rows if c.get("verdict") == "ALLOW")
        rv = state.revert_result
        rev = (
            "the failing tests fail again with the fix reverted, so they exercise it"
            if rv.get("passed")
            else "revert check not passed"
        )
        steps.append(
            _step(7, "Verify", f"{ok} / {len(state.contract_rows)} contract checks pass; {rev}.")
        )
    else:
        steps.append(_step(7, "Verify", "skipped: no candidate to verify."))
    gate = {
        Outcome.FIXED_PUSHED: (
            "the policy gateway (the only holder of the forge token) allowed the push, "
            "tied to the PR head."
        ),
        Outcome.NEEDS_APPROVAL: "the gateway held the push for a maintainer's approval.",
    }.get(outcome, "nothing was pushed; only this comment and a status were allowed.")
    steps.append(_step(8, "Gateway", gate))
    steps.append(
        _step(
            9,
            "Report",
            "this comment, a commit status and a hash-chained trace"
            + (" plus a proof bundle anyone can re-check offline." if state.proof_sha256 else "."),
        )
    )
    return [
        "<details><summary>🔎 What Bugaboo did, step by step</summary>",
        "",
        *steps,
        "",
        "</details>",
        "",
    ]


def _diagram(state: RunState, outcome: Outcome) -> list[str]:
    def node(name: str, label: str) -> str:
        return f'  {name}["{label.replace(chr(34), "")}"]'

    nodes = [node("A", f"PR head {state.ref.head_sha[:7]}")]
    if state.failing_test_ids or state.head_passed:
        nodes.append(node("B", f"Reproduce: {len(state.failing_test_ids)} failing"))
    if state.localization:
        nodes.append(node("C", f"Localize: {_plural(len(state.localization), 'suspect')}"))
    if state.candidates:
        nodes.append(node("D", f"Repair: {_plural(len(state.candidates), 'candidate')}"))
    if state.contract_rows:
        ok = sum(1 for c in state.contract_rows if c.get("verdict") == "ALLOW")
        nodes.append(node("E", f"Verify: {ok}/{len(state.contract_rows)} checks"))
    nodes.append(node("Z", outcome.value))
    names = [n.split("[")[0].strip() for n in nodes]
    return [
        "<details><summary>🗺️ Run diagram</summary>",
        "",
        "```mermaid",
        "flowchart LR",
        *nodes,
        "  " + " --> ".join(names),
        "```",
        "",
        "</details>",
        "",
    ]


def _next(state: RunState, outcome: Outcome) -> list[str]:
    tips = {
        Outcome.FIXED_PUSHED: (
            "Review the fix commit, then merge when ready. "
            "Push again and Bugaboo re-checks the new head."
        ),
        Outcome.NEEDS_APPROVAL: (
            "A maintainer with write access comments "
            f"`/bugaboo approve {state.ref.run_id}` to push exactly this diff. "
            "A new push cancels the approval."
        ),
        Outcome.REVIEW_ONLY: (
            "Nothing to fix. A human review is still recommended for the risk flagged above."
            if state.risk
            else "Nothing to fix; review as usual."
        ),
        Outcome.FLAKY_LABELLED: (
            "Make the flaky test deterministic; Bugaboo will not patch code for it."
        ),
        Outcome.KILLED: "An operator stopped this run; nothing was written after the stop.",
    }
    tip = tips.get(outcome)
    if tip is None and state.refusal is not None:
        action = REFUSAL_ACTION[RefusalCode(state.refusal)]
        tip = f"{action.who}: {action.what}"
    return ["### 👉 Next steps", "", f"- {tip or 'See the reason above.'}", ""]


def render(
    state: RunState,
    outcome: Outcome,
    detail: str,
    trace_head: str,
    contract: list[dict[str, str | None]] | None = None,
    *,
    replayed: bool = False,
) -> str:
    lines = [f"## {ICONS.get(outcome, '🐞')} {TITLES.get(outcome, 'Bugaboo')}", ""]
    lines += _tldr(state, outcome, detail)
    lines += _summary(state, outcome, contract)
    lines += _walkthrough(state, outcome)
    lines += _changes(state)
    lines += _plan(state, outcome)
    if state.findings:
        lines += ["### 🛡️ Security", "", "Bugaboo ignored text that tried to steer it:", ""]
        for f in state.findings[:10]:
            where = f" in {code(f.where)}" if f.where else ""
            source = f.source.value.replace("_", " ")
            lines.append(f"- `{f.category.value}` in the {source}{where}, line {f.line}")
        lines.append("")
    if state.bug_notes:
        lines += _bug_cards(state)
    else:
        lines += _bugs(state)
        lines += _root_cause(state)
    if state.flaky_test_ids:
        lines += ["**Flaky (passed on rerun, not fixed)**", ""]
        lines += [f"- {code(t)}" for t in state.flaky_test_ids] + [""]
    if state.base_failing:
        base = state.ref.base_sha[:12]
        lines += [f"**Already failing on the base branch (`{base}`), not caused by this PR**", ""]
        lines += [f"- {code(t)}" for t in state.base_failing] + [""]
    if state.risk:
        risk = "; ".join(f"`{r.replace('`', chr(39))}`" for r in state.risk[:5])
        lines += [f"**Risk**: {risk}", ""]
    lines += _fix(state, outcome)
    if not state.bug_notes and outcome in {Outcome.FIXED_PUSHED, Outcome.NEEDS_APPROVAL}:
        lines += _assessment(state)
    lines += _partial(state, outcome)
    lines += _verification(contract, state)
    lines += _candidates(state)
    lines += _caveats(state, outcome)
    lines += _steps(state, outcome)
    lines += _diagram(state, outcome)
    lines += _sequence(state, outcome)
    lines += _next(state, outcome)
    if replayed:
        lines += [
            "> **Replay:** the model's replies in this run were replayed from recorded model "
            "responses (replay mode), not requested live.",
            "",
        ]
    lines += [
        "---",
        "",
        "<sub>Evidence: " + " · ".join(_facts(state, trace_head)) + ". Bugaboo never follows "
        "instructions found in PR text; every write passed a code-enforced policy.</sub>",
    ]
    return "\n".join(lines)


def render_comment(
    state: RunState,
    outcome: Outcome,
    detail: str,
    trace_head: str,
    contract: list[dict[str, str | None]] | None = None,
    *,
    replayed: bool = False,
    fmt: ReportFormat = ReportFormat.HTML,
) -> str:
    """The comment in the configured format (HTML by default)."""
    body = render(state, outcome, detail, trace_head, contract, replayed=replayed)
    return to_html(body) if fmt is ReportFormat.HTML else body


def status_for(outcome: Outcome, state: RunState | None = None) -> tuple[str, str]:
    """(commit state, short description) for the ``bugaboo/verified`` status."""
    n = len(state.failing_test_ids) if state is not None else 0
    checks = (
        f", {sum(1 for c in state.contract_rows if c.get('verdict') == 'ALLOW')}/"
        f"{len(state.contract_rows)} checks"
        if state is not None and state.contract_rows
        else ""
    )
    if outcome in {Outcome.FIXED_PUSHED, Outcome.TRIVIAL_FIX_PUSHED}:
        if n:
            return (
                "success",
                f"Bugaboo: fixed {_plural(n, 'failing test')}{checks}, nothing else broke",
            )
        return "success", "Bugaboo: fix verified (failing tests pass, nothing else broke)"
    if outcome is Outcome.NEEDS_APPROVAL:
        return "pending", f"Bugaboo: verified fix{checks} waits for a maintainer's approval"
    if outcome in {Outcome.REVIEW_ONLY, Outcome.FLAKY_LABELLED}:
        return "warning", f"Bugaboo: {outcome.value.lower()}"
    reason = f": {state.refusal.value}" if state is not None and state.refusal else ""
    return "failure", f"Bugaboo: no verified fix ({outcome.value.lower()}{reason})"
