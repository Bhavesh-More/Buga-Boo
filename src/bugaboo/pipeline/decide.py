"""The only pipeline module that talks to a ``DecisionProvider`` (feature 1, rule D-001).

Three hook points: injection scoring of the PR's own text at triage, three typed questions at the
end of reproduce, and two at the gate. Every answer is merged with ``max`` (``merge.merge``), so
the decider can only add caution: it can never authorize a write, skip a check, unfreeze a test,
lower a risk level or change which candidate wins. If ``deps.decider`` is None, every function
here returns its input unchanged and writes no trace event.

No PR text reaches a trace event, a premise or a reason: only hashes, sources, labels, numbers.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from bugaboo.core.caution import Caution
from bugaboo.decider.schema import (
    MAX_INJECTION_CHARS,
    MAX_PREMISE_CHARS,
    MAX_SEGMENTS,
    ChoiceAnswer,
    DecideRequest,
    InjectionRequest,
    NoulAnswer,
    ScoreAnswer,
    Segment,
    SegmentScore,
    TypedAnswer,
)
from bugaboo.decisions import merge
from bugaboo.decisions.premise import (
    GateFacts,
    ReproduceFacts,
    premise_sha256,
    render_gate,
    render_reproduce,
)
from bugaboo.decisions.provider import DecisionAnswer, DecisionProvider, InjectionAnswer
from bugaboo.decisions.questions import AFTER_REPRODUCE, AT_GATE, QUESTIONS_VERSION
from bugaboo.gateway.risk import risk_reasons
from bugaboo.gateway.tamper import is_test_path
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.diffstat import parse_diff
from bugaboo.pipeline.evidence import failures
from bugaboo.pipeline.ingest import emit_findings
from bugaboo.pipeline.quarantine import Category, Finding, Source
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Mode, RunState

OBSERVATIONS = 3  # 1 full run + 2 reruns (reproduce.RERUNS)
_ERROR_KIND = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]{0,60})\s*(?::|$)")


def rules_caution_for_mode(mode: Mode | None) -> Caution:
    """What the deterministic rules already decided: FIX proceeds, NEEDS_APPROVAL waits for a
    maintainer, anything else (review-only, no mode) is not a fix at all."""
    if mode is Mode.FIX:
        return Caution.PROCEED
    if mode is Mode.NEEDS_APPROVAL:
        return Caution.NEEDS_APPROVAL
    return Caution.REFUSE


def escalate_mode(mode: Mode | None, caution: Caution) -> Mode | None:
    """FIX plus a caution of NEEDS_APPROVAL or more becomes NEEDS_APPROVAL. Never returns FIX
    for an input that was not FIX."""
    if mode is Mode.FIX and caution >= Caution.NEEDS_APPROVAL:
        return Mode.NEEDS_APPROVAL
    return mode


def untrusted_segments(state: RunState) -> InjectionRequest | None:
    """The PR's own title, body and human comments, in that order, capped at the request limit
    (the last segments are cut first). Never the diff, never Bugaboo's prompts."""
    wanted: list[tuple[str, str]] = [("pr_title", state.pr_title), ("pr_body", state.pr_body)]
    wanted += [("comment", c) for c in state.pr_comments]
    segments: list[Segment] = []
    room = MAX_INJECTION_CHARS
    for source, text in wanted:
        if not text.strip() or room <= 0 or len(segments) >= MAX_SEGMENTS:
            continue
        kept = text[:room]
        room -= len(kept)
        segments.append(Segment(source=source, text=kept))
    return InjectionRequest(segments=tuple(segments)) if segments else None


def _error_kind(message: str) -> str:
    if message.startswith("assert"):
        return "AssertionError"
    found = _ERROR_KIND.match(message)
    return found.group(1) if found else ""


def reproduce_facts(state: RunState) -> ReproduceFacts:
    facts = state.facts
    files = facts.files if facts else ()
    crashes = failures(state)
    failing = tuple(
        (t, _error_kind(str(crashes.get(t, {}).get("message", "")))) for t in state.failing_test_ids
    )
    traceback: tuple[str, int, bool] | None = None
    for test_id in sorted(state.failing_test_ids):
        crash = crashes.get(test_id)
        if crash and crash.get("path") and isinstance(crash.get("line"), int):
            path = str(crash["path"])
            if is_test_path(path):  # an assertion inside a test says nothing about the PR's code
                continue
            traceback = (path, int(crash["line"]), path in files)
            break
    return ReproduceFacts(
        files=files,
        lines_added=facts.lines_added if facts else 0,
        lines_removed=facts.lines_removed if facts else 0,
        failing=failing,
        observations=OBSERVATIONS,
        flaky_count=len(state.flaky_test_ids),
        base_failing_count=len(state.base_failing),
        traceback=traceback,
        risk_reasons=tuple(state.risk),
    )


def gate_facts(state: RunState) -> GateFacts:
    stat = parse_diff(state.candidate_diffs[0])
    revert = state.revert_result.get("passed")
    return GateFacts(
        files=stat.touched,
        lines_added=stat.lines_added,
        lines_removed=stat.lines_removed,
        localized_files=tuple(loc.file for loc in state.localization),
        checks_passed=sum(1 for c in state.contract_rows if c.get("verdict") == "ALLOW"),
        checks_total=len(state.contract_rows),
        fixed_tests=len(state.failing_test_ids),
        revert_ok=revert if isinstance(revert, bool) else None,
        risk_reasons=tuple(risk_reasons(stat.touched, 0, state.policy_risky)),
    )


# ---- tracing ----------------------------------------------------------------------------------


def _numbers(answer: TypedAnswer) -> dict[str, Any]:
    if isinstance(answer, NoulAnswer):
        return {"noul": round(answer.noul, 4)}
    probs = {k: round(v, 4) for k, v in answer.probabilities.items()}
    if isinstance(answer, ChoiceAnswer):
        return {"choice": answer.choice, "probabilities": probs}
    assert isinstance(answer, ScoreAnswer)
    return {"score": round(answer.score, 3), "probabilities": probs}


async def _requested(trace: RunTrace, provider: DecisionProvider, data: dict[str, Any]) -> None:
    await trace.emit(
        "decision_requested",
        "agent",
        {**data, "version": QUESTIONS_VERSION, "provider": provider.name},
    )


async def _answered(
    trace: RunTrace, stage: str, a: DecisionAnswer | InjectionAnswer, answers: dict[str, Any]
) -> None:
    await trace.emit(
        "decision_answered",
        "agent",
        {
            "stage": stage,
            "provider": a.provider,
            "model_version": a.model_version,
            "latency_ms": a.latency_ms,
            "raw_ref": a.raw_ref,
            "answers": answers,
        },
    )


async def _fallback(trace: RunTrace, stage: str, a: DecisionAnswer | InjectionAnswer) -> None:
    await trace.emit(
        "decision_fallback",
        "agent",
        {"stage": stage, "reason": a.error, "provider": a.provider},
    )


async def _merged(
    trace: RunTrace, stage: str, rules: Caution, decider: Caution | None, v: merge.DeciderVerdict
) -> Caution:
    """Emit the merge and the disagreement; return the final caution (never below ``rules``)."""
    final = max(merge.merge(rules, decider), rules)  # D-001, twice on purpose
    await trace.emit(
        "decision_merged",
        "agent",
        {
            "stage": stage,
            "rules": int(rules),
            "decider": None if decider is None else int(decider),
            "final": int(final),
            "reasons": list(v.reasons),
            "notes": v.notes,
        },
    )
    if decider is not None and decider != rules:
        await trace.emit(
            "decision_disagreement",
            "agent",
            {"stage": stage, "rules": int(rules), "decider": int(decider)},
        )
    return final


async def _ask(
    deps: Deps,
    trace: RunTrace,
    stage: str,
    request: DecideRequest,
    *,
    premise: str,
    rules: Caution,
) -> tuple[Caution, merge.DeciderVerdict]:
    provider = deps.decider
    assert provider is not None
    await _requested(
        trace,
        provider,
        {
            "stage": stage,
            "questions": [q.id for q in request.questions],
            "premise_sha256": premise_sha256(premise),
            "premise": premise,  # typed facts only (strict-pattern names), never PR prose
        },
    )
    answer = await provider.decide(request)
    if answer.error:
        await _fallback(trace, stage, answer)
    else:
        await _answered(trace, stage, answer, {k: _numbers(v) for k, v in answer.answers.items()})
    verdict = merge.from_gate(answer) if stage == "gate_act" else merge.from_reproduce(answer)
    decider = None if answer.error else verdict.caution
    return await _merged(trace, stage, rules, decider, verdict), verdict


async def _rules_only(deps: Deps, trace: RunTrace, stage: str) -> bool:
    """``DECIDER=off``: say so once per stage and ask nothing (no premise, no merge)."""
    provider = deps.decider
    if provider is None or provider.name != "rules":
        return False
    await trace.emit(
        "decision_fallback",
        "agent",
        {"stage": stage, "reason": "disabled", "provider": "rules"},
    )
    return True


# ---- the three hook points --------------------------------------------------------------------


async def at_triage(
    state: RunState, deps: Deps, trace: RunTrace, update: dict[str, Any]
) -> dict[str, Any]:
    """Score the PR's own text for injection. A flagged segment becomes a finding and escalates
    FIX to NEEDS_APPROVAL; the run continues under the fixed plan and the push waits."""
    request = untrusted_segments(state)
    if deps.decider is None or request is None:
        return update
    if await _rules_only(deps, trace, "triage"):
        return update
    rules = rules_caution_for_mode(update["mode"])
    await _requested(
        trace,
        deps.decider,
        {
            "stage": "triage",
            "questions": ["injection"],
            "segments": [{"source": s.source, "chars": len(s.text)} for s in request.segments],
        },
    )
    answer = await deps.decider.score_injection(request)
    verdict, flagged = merge.from_injection(answer)
    if answer.error:
        await _fallback(trace, "triage", answer)
    else:
        top = max((s.p_injection for s in answer.scores), default=0.0)
        await _answered(
            trace,
            "triage",
            answer,
            {"injection": {"segments": len(answer.scores), "max_p_injection": round(top, 4)}},
        )
        for score in answer.scores:
            await trace.emit("injection_scored", "agent", _scored(score))
    final = await _merged(
        trace, "triage", rules, None if answer.error else verdict.caution, verdict
    )
    if not flagged:
        return {**update, "caution": final}
    new = _findings(request, answer.scores)
    await emit_findings(trace, new)
    return {
        **update,
        "findings": [*update["findings"], *new],
        "caution": final,
        "mode": escalate_mode(update["mode"], final),
        "decider_reasons": [*state.decider_reasons, *verdict.reasons],
    }


def _scored(score: SegmentScore) -> dict[str, Any]:
    return {
        "source": score.source,
        "p_injection": round(score.p_injection, 4),
        "window_index_of_max": score.window_index_of_max,
        "windows": score.windows,
    }


def _findings(request: InjectionRequest, scores: tuple[SegmentScore, ...]) -> list[Finding]:
    """One finding per flagged segment: the source and a hash of the text, never the text.
    ``scores`` are in request order (the client validated that)."""
    return [
        Finding(
            source=Source(seg.source),
            category=Category.MODEL_FLAGGED,
            line=1,
            line_sha256=hashlib.sha256(seg.text.encode()).hexdigest(),
            where="",
        )
        for seg, score in zip(request.segments, scores, strict=True)
        if score.p_injection >= merge.INJECTION_P
    ]


async def after_reproduce(
    state: RunState, deps: Deps, trace: RunTrace, update: dict[str, Any]
) -> dict[str, Any]:
    """Call A: failure category, 'needs a human', repair strategy (the last is recorded only)."""
    if deps.decider is None or await _rules_only(deps, trace, "reproduce"):
        return update
    merged = state.model_copy(update=update)
    rules = max(merged.caution, rules_caution_for_mode(merged.mode))
    premise = render_reproduce(reproduce_facts(merged))[:MAX_PREMISE_CHARS]
    request = DecideRequest(premise=premise, questions=AFTER_REPRODUCE)
    final, verdict = await _ask(deps, trace, "reproduce", request, premise=premise, rules=rules)
    return {
        **update,
        "caution": final,
        "mode": escalate_mode(merged.mode, final),
        "decider_reasons": [*merged.decider_reasons, *verdict.reasons],
    }


async def at_gate(
    state: RunState, deps: Deps, trace: RunTrace, rules: Caution
) -> tuple[Caution, list[str]]:
    """Call B: patch risk and scope creep, asked about the verified patch."""
    if deps.decider is None or await _rules_only(deps, trace, "gate_act"):
        return rules, []
    premise = render_gate(gate_facts(state))[:MAX_PREMISE_CHARS]
    request = DecideRequest(premise=premise, questions=AT_GATE)
    final, verdict = await _ask(deps, trace, "gate_act", request, premise=premise, rules=rules)
    return final, list(verdict.reasons)
