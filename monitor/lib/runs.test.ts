import { describe, expect, it } from "vitest";

import {
  empty,
  formatUsd,
  isActive,
  killRequest,
  MAX_RUNS,
  parseEvent,
  reduce,
  type State,
} from "./runs";

let seq = 0;
const ev = (kind: string, data: Record<string, unknown> = {}, run = "run-a") => ({
  run_id: run,
  seq: seq++,
  kind,
  actor: "agent",
  data,
});
const fold = (events: ReturnType<typeof ev>[], start: State = empty) =>
  events.reduce((s, e) => reduce(s, e), start);

describe("reduce", () => {
  it("tracks stage, lanes, verdicts, cost and outcome", () => {
    seq = 0;
    const s = fold([
      ev("run_started", { pr_number: 1 }),
      ev("stage_start", { stage: "repair" }),
      ev("llm_call", { input_tokens: 1000, output_tokens: 100, usd: 0.006 }),
      ev("repair_attempt", {
        attempt: 1,
        files: ["a.py"],
        diff_lines: 2,
        failing_tests_pass: true,
      }),
      ev("stage_end", { stage: "repair" }),
      ev("gateway_verdict", { kind: "push_commit", verdict: "DENY", rules: ["PATH_CI_CONFIG"] }),
      ev("llm_call", { input_tokens: 10, output_tokens: 1, usd: 0.001, replayed: true }),
      ev("outcome", { outcome: "REFUSED_POLICY", refusal: "protected_path", detail: "no" }),
      ev("run_finished", { outcome: "REFUSED_POLICY" }),
    ]);
    const c = s.runs["run-a"]!;
    expect(c.pr).toBe(1);
    expect(c.stagesDone).toEqual(["repair"]);
    expect(c.lanes).toEqual([{ attempt: 1, lane: 0, files: ["a.py"], diffLines: 2, passed: true }]);
    expect(c.verdicts).toEqual([
      { kind: "push_commit", verdict: "DENY", rules: ["PATH_CI_CONFIG"] },
    ]);
    expect([c.tokens, c.usd, c.llmCalls, c.replayed]).toEqual([1111, 0.007, 2, true]);
    expect([c.outcome, c.refusal, c.stage]).toEqual([
      "REFUSED_POLICY",
      "protected_path",
      "finished",
    ]);
    expect(isActive(c)).toBe(false);
  });

  it("shows a kill with its latency and cancelled intents", () => {
    seq = 0;
    const s = fold([
      ev("stage_start", { stage: "reproduce" }),
      ev("paused", { stage: "reproduce" }),
      ev("kill_engaged", { level: "stop", cancelled_intents: ["int-1", "int-2"] }),
      ev("killed", { level: "stop", latency_ms: 80.7, containers_killed: 1 }),
    ]);
    const c = s.runs["run-a"]!;
    expect(c.killed).toEqual({ level: "stop", latencyMs: 80.7, containers: 1 });
    expect([c.outcome, c.stage, c.paused, c.cancelledIntents]).toEqual([
      "KILLED",
      "killed",
      false,
      2,
    ]);
  });

  it("ignores duplicate and older events (SSE replays after a reconnect)", () => {
    seq = 0;
    const a = ev("llm_call", { input_tokens: 5, output_tokens: 5, usd: 1 });
    const s1 = fold([a]);
    expect(reduce(s1, a)).toBe(s1);
    expect(fold([a, a]).runs["run-a"]!.usd).toBe(1);
  });

  it("keeps the newest runs first and at most MAX_RUNS", () => {
    seq = 0;
    let s = empty;
    for (let i = 0; i < MAX_RUNS + 5; i++) s = reduce(s, ev("run_started", {}, `run-${i}`));
    expect(s.order).toHaveLength(MAX_RUNS);
    expect(s.order[0]).toBe(`run-${MAX_RUNS + 4}`);
    expect(Object.keys(s.runs)).toHaveLength(MAX_RUNS);
  });

  it("survives junk data fields", () => {
    seq = 0;
    const s = fold([
      ev("llm_call", { input_tokens: "lots", usd: Number.NaN }),
      ev("repair_attempt", { files: [1, "a.py"] }),
    ]);
    expect(s.runs["run-a"]!.tokens).toBe(0);
    expect(s.runs["run-a"]!.lanes[0]!.files).toEqual(["a.py"]);
  });
});

describe("parseEvent", () => {
  it("accepts trace events and rejects junk", () => {
    expect(
      parseEvent('{"run_id":"run-a","seq":0,"kind":"x","actor":"agent","data":{}}')?.kind,
    ).toBe("x");
    for (const bad of [
      "{",
      "null",
      "[]",
      '{"run_id":"../x","seq":0,"kind":"x"}',
      '{"run_id":"run-a","kind":"x"}',
    ])
      expect(parseEvent(bad)).toBeNull();
  });
});

describe("killRequest", () => {
  it("allows only known levels, an optional valid run id, and no other fields", () => {
    expect(killRequest({ level: "stop" })).toEqual({ level: "stop", run_id: null });
    expect(killRequest({ level: "pause", run_id: "run-20261128T1-ab" })).toEqual({
      level: "pause",
      run_id: "run-20261128T1-ab",
    });
    for (const bad of [
      null,
      {},
      { level: "nuke" },
      { level: "stop", run_id: "../x" },
      { level: "stop", force: true },
      { level: "stop", run_id: 3 },
    ])
      expect(killRequest(bad)).toBeNull();
  });
});

describe("formatUsd", () => {
  it("shows four decimals", () => expect(formatUsd(0.0061)).toBe("$0.0061"));
});
