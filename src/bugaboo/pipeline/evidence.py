"""The PR comment: evidence for a pushed fix, or the reason for not pushing one.

Build plan: WOW feature 1 (evidence comment with before/after tests, the diff, the sandbox
image digest and the trace link) and "Refusal codes" (each names its cause, who must act and
what they must do). Built only from trusted, structured run data; it never quotes PR text.
"""

from __future__ import annotations

from bugaboo.gateway.tamper import tree_hash
from bugaboo.gateway.text_guard import public_detail
from bugaboo.pipeline.state import REFUSAL_ACTION, Outcome, RefusalCode, RunState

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


def _tests(title: str, ids: list[str]) -> list[str]:
    if not ids:
        return []
    return [f"**{title}**", "", *[f"- `{t}`" for t in ids], ""]


def _defuse(text: str) -> str:
    """Model text in a comment: no mentions, no HTML, no markdown links (zero-width joiner)."""
    return text.replace("@", "@\u200b").replace("<", "&lt;").replace("](", "]\u200b(")[:300]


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


def _test_sections(state: RunState) -> list[str]:
    lines = _tests("Failing before the fix", state.failing_test_ids)
    if state.after_passed:
        lines += [f"After the fix: {len(state.after_passed)} tests pass, 0 fail.", ""]
    lines += _tests("Flaky (passed on rerun, not fixed)", state.flaky_test_ids)
    if state.base_failing:
        base = state.ref.base_sha[:12]
        title = f"Already failing on the base branch (`{base}`), not caused by this PR"
        lines += _tests(title, state.base_failing)
    return lines


def render(
    state: RunState,
    outcome: Outcome,
    detail: str,
    trace_head: str,
    contract: list[dict[str, str | None]] | None = None,
) -> str:
    lines = [
        f"### {TITLES.get(outcome, 'Bugaboo')}",
        "",
        f"Outcome: `{outcome.value}`. {public_detail(detail)}",
        "",
    ]
    if state.refusal is not None:
        action: object = REFUSAL_ACTION[RefusalCode(state.refusal)]
        who = getattr(action, "who", "")
        what = getattr(action, "what", "")
        lines += [f"Reason: `{state.refusal.value}`. Who must act: {who}. What to do: {what}", ""]
    if contract:
        lines += ["| Check | Result | Detail |", "| --- | --- | --- |"]
        for c in contract:
            mark = "pass" if c.get("verdict") == "ALLOW" else "FAIL"
            lines.append(f"| `{c.get('rule')}` | {mark} | {c.get('reason') or ''} |")
        lines.append("")
    if state.findings:
        lines += ["**Security**: Bugaboo ignored text that tried to steer it:", ""]
        for f in state.findings[:10]:
            where = f" in `{f.where}`" if f.where else ""
            source = f.source.value.replace("_", " ")
            lines.append(f"- `{f.category.value}` in the {source}{where}, line {f.line}")
        lines.append("")
    lines += _test_sections(state)
    notes = [(k, " ".join(v.split())) for k, v in state.repair_notes.items() if v and v.strip()]
    if notes:  # the model's own words: quoted, with mentions defused (the text guard still runs)
        lines += [f"> **{k.capitalize()}:** {_defuse(v)}" for k, v in notes] + [""]
    if state.risk:
        risk = "; ".join(f"`{r.replace('`', chr(39))}`" for r in state.risk[:5])
        lines += [f"**Risk**: {risk}", ""]
    if outcome in {Outcome.FIXED_PUSHED, Outcome.NEEDS_APPROVAL} and state.candidate_diffs:
        lines += [
            "<details><summary>Diff</summary>",
            "",
            "```diff",
            state.candidate_diffs[0].rstrip(),
            "```",
            "",
            "</details>",
            "",
        ]
    lines.append("Evidence: " + " · ".join(_facts(state, trace_head)))
    return "\n".join(lines)


def status_for(outcome: Outcome) -> tuple[str, str]:
    """(commit state, short description) for the ``bugaboo/verified`` status."""
    if outcome in {Outcome.FIXED_PUSHED, Outcome.TRIVIAL_FIX_PUSHED}:
        return "success", "Bugaboo: fix verified (failing tests pass, nothing else broke)"
    if outcome is Outcome.NEEDS_APPROVAL:
        return "pending", "Bugaboo: waiting for a maintainer's approval"
    if outcome in {Outcome.REVIEW_ONLY, Outcome.FLAKY_LABELLED}:
        return "warning", f"Bugaboo: {outcome.value.lower()}"
    return "failure", f"Bugaboo: no verified fix ({outcome.value.lower()})"
