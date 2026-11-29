import { describe as group, expect, it } from "vitest";

import { describe, explainStage, summarize } from "@/lib/detail";
import type { TraceEvent } from "@/lib/runs";

group("describe covers the decision layer", () => {
  const e = (kind: string, data: Record<string, unknown>): TraceEvent => ({
    run_id: "run-1",
    seq: 1,
    kind,
    actor: "agent",
    data,
  });

  it("says what the decider changed, with its reasons", () => {
    expect(
      describe(
        e("decision_merged", {
          stage: "gate_act",
          rules: 0,
          final: 2,
          reasons: ["the local decision model rates the patch risk 3.5 of 4"],
        }),
      ),
    ).toBe(
      "decision (gate_act): caution 0 → 2: the local decision model rates the patch risk 3.5 of 4",
    );
    expect(
      describe(e("decision_merged", { stage: "triage", rules: 0, final: 0, reasons: [] })),
    ).toBe("decision (triage): caution 0 → 0");
  });

  it("says when the layer fell back to the rules", () => {
    expect(describe(e("decision_fallback", { stage: "reproduce", reason: "timeout" }))).toBe(
      "decision layer unavailable at reproduce (timeout); rules only",
    );
  });

  it("shows the injection score without any PR text", () => {
    expect(describe(e("injection_scored", { source: "pr_body", p_injection: 0.954 }))).toBe(
      "injection model: pr body p=0.95",
    );
  });

  it("flags a disagreement", () => {
    expect(describe(e("decision_disagreement", { stage: "gate_act", rules: 2, decider: 0 }))).toBe(
      "decider and rules disagree at gate_act (rules 2, decider 0)",
    );
  });
});

group("describe covers the common events", () => {
  it("gives each a sentence, not a bare kind name", () => {
    const e = (kind: string, data: Record<string, unknown>): TraceEvent => ({
      run_id: "run-1",
      seq: 1,
      kind,
      actor: "agent",
      data,
    });
    const kinds: [string, Record<string, unknown>][] = [
      ["action_plan", { allowed: ["post_comment"] }],
      ["budgets", { attempts: 4, diff_lines: 60, tokens: 1000, wall_time_s: 480 }],
      ["pr_facts", { files: ["a.py"], lines_added: 1, lines_removed: 2 }],
      ["risk", { level: "low", reasons: [] }],
      ["triage", { mode: "fix", lines_changed: 2 }],
      ["blame", { base_sha: "abcdef123", pr_caused: ["t"], pre_existing: [] }],
      ["quarantine_read", { files: [], test_ids: [], dropped: 0 }],
      ["kill_engaged", { level: "stop", scope: "all", cancelled_intents: ["i"] }],
    ];
    for (const [kind, data] of kinds)
      expect(describe(e(kind, data))).not.toBe(kind.replace(/_/g, " "));
    expect(
      describe(e("localized", { top: [{ file: "a.py", start_line: 3, function: "f" }] })),
    ).toBe("localized: top suspect a.py:3 f()");
  });

  it("explains a skipped and an unreached stage in plain words", () => {
    const e = (seq: number, kind: string, data: Record<string, unknown>): TraceEvent => ({
      run_id: "run-1",
      seq,
      kind,
      actor: "agent",
      data,
    });
    const d = summarize(
      "run-1",
      [
        e(0, "stage_start", { stage: "localize" }),
        e(1, "stage_skipped", { stage: "localize", reason: "outcome_decided" }),
      ],
      true,
    );
    expect(explainStage(d, "localize")).toContain("Skipped (outcome decided)");
    expect(explainStage(d, "repair")).toBe("Not reached in this run.");
  });
});

let seq = 0;
const ev = (kind: string, data: Record<string, unknown> = {}, actor = "agent"): TraceEvent => ({
  run_id: "run-1",
  seq: seq++,
  kind,
  actor,
  ts: new Date(Date.UTC(2026, 10, 29, 10, 0, seq)).toISOString(),
  data,
});

function fixedRun(): TraceEvent[] {
  seq = 0;
  return [
    ev(
      "run_opened",
      {
        pr_number: 7,
        head_repo: "bb-admin/invoicekit",
        head_ref: "scenario/S18-subtle-rounding",
        base_ref: "main",
        author: "alice",
        head_sha: "abc123def456",
        action: "synchronized",
      },
      "forge",
    ),
    ev("budgets", { usd: 0.5, tokens: 200000, attempts: 4, wall_time_s: 480, diff_lines: 60 }),
    ev("stage_start", { stage: "trigger" }),
    ev("stage_end", { stage: "trigger", duration_ms: 3 }),
    ev("risk", { level: "low", reasons: [] }),
    ev("stage_start", { stage: "reproduce" }),
    ev("sandbox_run", { label: "head_full_suite", exit_code: 1, duration_s: 0.6 }, "sandbox"),
    ev("tests_at_head", { passed: 29, failed: ["t::a"] }),
    ev("reproduced", { failing: ["t::a"], flaky: [] }),
    ev("blame", { pre_existing: [] }),
    ev("tests_frozen", { files: 5 }),
    ev("stage_end", { stage: "reproduce", duration_ms: 2400 }),
    ev("stage_skipped", { stage: "localize", reason: "x" }),
    ev("llm_call", {
      model: "m-free",
      input_tokens: 100,
      output_tokens: 50,
      usd: 0,
      replayed: true,
      purpose: "repair 1",
    }),
    ev("repair_attempt", {
      attempt: 1,
      lane: 0,
      files: ["a.py"],
      diff_lines: 9,
      failing_tests_pass: false,
      reason: "",
    }),
    ev("escalated", { lanes: 3, reason: "contract failed" }),
    ev("repair_attempt", {
      attempt: 2,
      lane: 1,
      files: ["a.py"],
      diff_lines: 2,
      failing_tests_pass: true,
    }),
    ev("candidate_selected", {
      winner: 1,
      results: [{ lane: 0, reason: "breaks 1 test" }, { lane: 1 }],
    }),
    ev("contract", {
      conditions: [
        { rule: "CONTRACT_FAIL_TO_PASS", verdict: "ALLOW", reason: "1 now pass" },
        { rule: "CONTRACT_SCOPE", verdict: "DENY", reason: "too big" },
      ],
    }),
    ev("revert_check", { passed: true, unexercised: [], still_passing: [] }),
    ev(
      "gateway_verdict",
      { intent_id: "i1", kind: "push_commit", verdict: "ALLOW", rules: [] },
      "gateway",
    ),
    ev(
      "intent_executed",
      { intent_id: "i1", kind: "push_commit", result: { commit: "deadbeefcafe0000" } },
      "gateway",
    ),
    ev(
      "gateway_verdict",
      { intent_id: "i2", kind: "post_comment", verdict: "ALLOW", rules: [] },
      "gateway",
    ),
    ev(
      "intent_executed",
      { intent_id: "i2", kind: "post_comment", result: { comment_id: 669 } },
      "gateway",
    ),
    ev("injection_flagged", {
      category: "instruction_override",
      source: "pr_body",
      line: 1,
      severe: true,
    }),
    ev("outcome", { outcome: "FIXED_PUSHED", detail: "pushed deadbeef" }),
    ev("proof_bundle", { bundle_sha256: "f".repeat(64) }),
    ev("run_finished", { outcome: "FIXED_PUSHED" }),
  ];
}

group("summarize", () => {
  it("folds a full run into the detail view", () => {
    const d = summarize("run-1", fixedRun(), true);
    expect(d.pr).toBe(7);
    expect(d.repo).toBe("bb-admin/invoicekit");
    expect(d.author).toBe("alice");
    expect(d.failing).toEqual(["t::a"]);
    expect(d.testsAtHead).toEqual({ passed: 29, failed: 1 });
    expect(d.frozenFiles).toBe(5);
    expect(d.lanes.map((l) => [l.lane, l.passed])).toEqual([
      [0, false],
      [1, true],
    ]);
    expect(d.lanes[0]?.reason).toBe("breaks 1 test");
    expect(d.winner).toBe(1);
    expect(d.escalated).toBe("contract failed");
    expect(d.contract.map((c) => c.verdict)).toEqual(["ALLOW", "DENY"]);
    expect(d.revert?.passed).toBe(true);
    expect(d.pushedCommit).toBe("deadbeefcafe0000");
    expect(d.commentIds).toEqual([669]);
    expect(d.verdicts.map((v) => v.executed)).toEqual(["commit deadbeefcafe", "comment posted"]);
    expect(d.findings).toEqual([
      { category: "instruction_override", source: "pr_body", line: 1, severe: true },
    ]);
    expect(d.llm).toEqual({ calls: 1, tokens: 150, usd: 0, models: ["m-free"], replayed: true });
    expect(d.outcome).toBe("FIXED_PUSHED");
    expect(d.proofSha).toHaveLength(64);
    expect(d.chainOk).toBe(true);
    expect(d.timeline).toHaveLength(fixedRun().length);
  });

  it("marks stages done, skipped and pending, and hides approval unless reached", () => {
    const d = summarize("run-1", fixedRun(), true);
    const status = Object.fromEntries(d.stages.map((s) => [s.name, s.status]));
    expect(status.trigger).toBe("done");
    expect(status.reproduce).toBe("done");
    expect(status.localize).toBe("skipped");
    expect(status.report).toBe("pending");
    expect(d.stages.find((s) => s.name === "approval")).toBeUndefined();
    expect(d.stages.find((s) => s.name === "reproduce")?.durationMs).toBe(2400);
  });

  it("hides the pass-through approval step on runs that never waited", () => {
    seq = 0;
    const d = summarize(
      "run-1",
      [
        ev("stage_start", { stage: "approval" }),
        ev("stage_end", { stage: "approval", duration_ms: 1 }),
        ev("run_finished", { outcome: "REVIEW_ONLY" }),
      ],
      true,
    );
    expect(d.stages.map((s) => s.name)).not.toContain("approval");
  });

  it("a skipped stage stays skipped after its stage_end (real trace order)", () => {
    seq = 0;
    const d = summarize(
      "run-1",
      [
        ev("stage_start", { stage: "localize" }),
        ev("stage_skipped", { stage: "localize", reason: "outcome_decided" }),
        ev("stage_end", { stage: "localize", duration_ms: 0 }),
        ev("run_finished", { outcome: "REVIEW_ONLY" }),
      ],
      true,
    );
    expect(d.stages.find((s) => s.name === "localize")?.status).toBe("skipped");
  });

  it("keeps a stage active while the run is still going", () => {
    seq = 0;
    const d = summarize("run-1", [ev("stage_start", { stage: "repair" })], true);
    expect(d.stages.find((s) => s.name === "repair")?.status).toBe("active");
    expect(d.currentStage).toBe("repair");
    expect(d.outcome).toBeUndefined();
  });

  it("an errored stage stays errored even after its stage_end", () => {
    seq = 0;
    const d = summarize(
      "run-1",
      [
        ev("stage_start", { stage: "repair" }),
        ev("stage_error", { stage: "repair", error: "LLMReplayMissError" }),
        ev("stage_end", { stage: "repair", duration_ms: 5 }),
      ],
      true,
    );
    expect(d.stages.find((s) => s.name === "repair")?.status).toBe("error");
  });

  it("shows the approval step waiting, then granted", () => {
    seq = 0;
    const waiting = [
      ev("stage_start", { stage: "approval" }),
      ev("approval_requested", { intent_id: "i" }),
      ev("approval_ignored", { reason: "no_write_permission", approver: "mallory" }),
      ev("run_waiting", { outcome: "NEEDS_APPROVAL" }),
    ];
    const d = summarize("run-1", waiting, true);
    expect(d.approval).toEqual({
      state: "waiting",
      approver: "mallory",
      reason: "no_write_permission",
    });
    expect(d.stages.find((s) => s.name === "approval")?.status).toBe("active");
    const granted = summarize(
      "run-1",
      [...waiting, ev("approval_granted", { approver: "bob" })],
      true,
    );
    expect(granted.approval).toEqual({ state: "granted", approver: "bob" });
  });

  it("records lapsed intents and kills", () => {
    seq = 0;
    const d = summarize(
      "run-1",
      [
        ev("gateway_verdict", { intent_id: "i", kind: "post_comment", verdict: "ALLOW" }),
        ev("intent_lapsed", { intent_id: "i", reason: "PR head moved" }),
        ev("killed", { level: "stop", latency_ms: 12, containers_killed: 2 }, "kill"),
      ],
      false,
    );
    expect(d.verdicts[0]?.lapsed).toBe("PR head moved");
    expect(d.killed).toEqual({ level: "stop", latencyMs: 12, containers: 2 });
    expect(d.outcome).toBe("KILLED");
    expect(d.chainOk).toBe(false);
  });

  it("sorts out-of-order events and ignores malformed fields", () => {
    seq = 0;
    const a = ev("reproduced", { failing: ["x", 3, null], flaky: "nope" });
    const b = ev("tests_at_head", { passed: "many", failed: null });
    const d = summarize("run-1", [b, a], true);
    expect(d.timeline.map((t) => t.kind)).toEqual(["reproduced", "tests_at_head"]);
    expect(d.failing).toEqual(["x"]);
    expect(d.flaky).toEqual([]);
    expect(d.testsAtHead).toEqual({ passed: 0, failed: 0 });
  });
});

group("describe", () => {
  it("gives every event a one-line description built from trace fields", () => {
    for (const e of fixedRun()) expect(describe(e).length).toBeGreaterThan(3);
    seq = 0;
    expect(
      describe(
        ev("gateway_verdict", { kind: "push_commit", verdict: "DENY", rules: ["FROZEN_TEST"] }),
      ),
    ).toBe("gateway DENY push_commit (FROZEN_TEST)");
    expect(describe(ev("some_new_kind"))).toBe("some new kind");
  });
});
