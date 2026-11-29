/**
 * Folds one run's full trace (GET /runs/{id}/trace) into what the run detail view shows:
 * the PR it is for, each pipeline stage, the reproduced tests, localization, candidate lanes,
 * the verification contract, gateway verdicts, cost and the outcome. Pure, so it is unit-tested.
 * Everything here is data from the trace; no free text from the PR is in it.
 */
import type { TraceEvent } from "@/lib/runs";

export const STAGES = [
  "trigger",
  "ingest",
  "triage",
  "reproduce",
  "localize",
  "repair",
  "select",
  "gate_act",
  "report",
  "approval",
] as const;
export type StageName = (typeof STAGES)[number];

export const STAGE_INFO: Record<StageName, { title: string; what: string }> = {
  trigger: { title: "Trigger", what: "Webhook received; fixed action plan chosen from the event" },
  ingest: { title: "Read PR", what: "Quarantined reader turns PR text into typed facts" },
  triage: { title: "Triage", what: "Decide fix, review-only or refuse" },
  reproduce: { title: "Reproduce", what: "Run tests in the locked sandbox; freeze test files" },
  localize: { title: "Localize", what: "Find the code to change from the diff and stack" },
  repair: { title: "Repair", what: "Model proposes a fix; up to 3 parallel lanes on failure" },
  select: { title: "Verify", what: "Contract + revert check; tests pick the smallest fix" },
  gate_act: { title: "Gateway", what: "Policy checks every write, then executes it" },
  report: { title: "Report", what: "Evidence comment, status and proof bundle" },
  approval: { title: "Approval", what: "Waits for a maintainer's /bugaboo approve" },
};

export type StageStatus = "done" | "active" | "skipped" | "error" | "pending";
export type StageRow = { name: StageName; status: StageStatus; durationMs?: number; note?: string };
export type Lane = {
  lane: number;
  attempt: number;
  files: string[];
  diffLines: number;
  passed: boolean;
  reason: string;
};
export type Check = { rule: string; verdict: string; reason: string };
export type GatewayVerdict = {
  kind: string;
  verdict: string;
  rules: string[];
  reasons: string[];
  intentId: string;
  executed?: string;
  lapsed?: string;
};
export type Finding = { category: string; source: string; line: number; severe: boolean };
export type Location = {
  file: string;
  fn: string | null;
  startLine: number;
  endLine: number;
  reasons: string[];
};
export type TimelineRow = {
  seq: number;
  ts?: string;
  kind: string;
  actor: string;
  text: string;
  stage?: StageName;
  data: Record<string, unknown>;
};

export type RunDetail = {
  runId: string;
  chainOk: boolean;
  pr?: number;
  repo?: string;
  headRef?: string;
  baseRef?: string;
  author?: string;
  headSha?: string;
  baseSha?: string;
  trigger?: string;
  startedAt?: string;
  finishedAt?: string;
  stages: StageRow[];
  currentStage?: StageName;
  testsAtHead?: { passed: number; failed: number };
  failing: string[];
  flaky: string[];
  preExisting: string[];
  hanging: string[];
  frozenFiles?: number;
  risk?: { level: string; reasons: string[] };
  mode?: string;
  findings: Finding[];
  localized: Location[];
  lanes: Lane[];
  escalated?: string;
  winner?: number;
  contract: Check[];
  revert?: { passed: boolean; unexercised: string[]; stillPassing: string[] };
  verdicts: GatewayVerdict[];
  pushedCommit?: string;
  commentIds: number[];
  statusSet?: string;
  approval?: { state: "waiting" | "granted" | "ignored"; approver?: string; reason?: string };
  llm: { calls: number; tokens: number; usd: number; models: string[]; replayed: boolean };
  budgets?: { usd: number; tokens: number; attempts: number; wallTimeS: number; diffLines: number };
  sandboxRuns: number;
  outcome?: string;
  detail?: string;
  refusal?: string;
  proofSha?: string;
  killed?: { level: string; latencyMs: number; containers: number };
  timeline: TimelineRow[];
};

const str = (v: unknown, d = ""): string => (typeof v === "string" ? v : d);
const num = (v: unknown, d = 0): number => (typeof v === "number" && Number.isFinite(v) ? v : d);
const strs = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
const obj = (v: unknown): Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
const objs = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.map(obj) : []);
const isStage = (s: string): s is StageName => (STAGES as readonly string[]).includes(s);

/** One short line per event for the timeline. Only trace fields, never PR text. */
export function describe(e: TraceEvent): string {
  const d = e.data;
  switch (e.kind) {
    case "run_opened":
      return `PR #${num(d.pr_number)} ${str(d.action)} by ${str(d.author)}`;
    case "stage_start":
      return `${str(d.stage)} started`;
    case "stage_end":
      return `${str(d.stage)} done in ${num(d.duration_ms).toFixed(0)} ms`;
    case "stage_skipped":
      return `${str(d.stage)} skipped (${str(d.reason)})`;
    case "stage_error":
      return `${str(d.stage)} failed: ${str(d.error)}`;
    case "sandbox_run":
      return `sandbox ${str(d.label)}: exit ${num(d.exit_code)} in ${num(d.duration_s).toFixed(1)} s`;
    case "tests_at_head":
      return `${num(d.passed)} passed, ${strs(d.failed).length} failed at head`;
    case "reproduced":
      return `${strs(d.failing).length} failing test(s) reproduced`;
    case "tests_frozen":
      return `${num(d.files)} test file(s) hash-frozen`;
    case "llm_call":
      return `model call: ${str(d.purpose)} (${num(d.input_tokens) + num(d.output_tokens)} tokens${d.replayed === true ? ", replayed" : ""})`;
    case "llm_output_invalid":
      return `model reply invalid (attempt ${num(d.attempt)}); retrying`;
    case "repair_attempt":
      return `lane ${num(d.lane)}: ${num(d.diff_lines)}-line diff, ${d.failing_tests_pass === true ? "failing tests pass" : "rejected"}`;
    case "escalated":
      return `escalated to ${num(d.lanes)} lanes: ${str(d.reason)}`;
    case "candidate_selected":
      return `lane ${num(d.winner, -1)} selected by tests`;
    case "contract":
      return `contract: ${objs(d.conditions).filter((c) => c.verdict === "ALLOW").length}/${objs(d.conditions).length} conditions pass`;
    case "revert_check":
      return `revert check ${d.passed === true ? "passed" : "failed"}`;
    case "gateway_verdict":
      return `gateway ${str(d.verdict)} ${str(d.kind)}${strs(d.rules).length ? ` (${strs(d.rules).join(", ")})` : ""}`;
    case "intent_executed":
      return `executed ${str(d.kind)}`;
    case "intent_lapsed":
      return `intent lapsed: ${str(d.reason)}`;
    case "injection_flagged":
      return `injection flagged: ${str(d.category)} in ${str(d.source).replace(/_/g, " ")}`;
    case "outcome":
      return `outcome ${str(d.outcome)}`;
    case "killed":
      return `killed (${str(d.level)}) in ${num(d.latency_ms)} ms`;
    case "kill_engaged":
      return `kill switch: ${str(d.level)} engaged for ${str(d.scope) || "this run"} (${strs(d.cancelled_intents).length} pending write(s) cancelled)`;
    case "action_plan":
      return `allowed actions (fixed by event type): ${strs(d.allowed).join(", ") || "none"}`;
    case "budgets":
      return `budgets: ${num(d.attempts)} candidates, ${num(d.diff_lines)} diff lines, ${num(d.tokens).toLocaleString()} tokens, ${num(d.wall_time_s) / 60} min`;
    case "pr_facts":
      return `PR facts: ${strs(d.files).length} file(s), +${num(d.lines_added)} −${num(d.lines_removed)}, ${num(d.comments_scanned)} comment(s) scanned, ${num(d.findings)} finding(s)`;
    case "risk":
      return `risk ${str(d.level)}${strs(d.reasons).length ? `: ${strs(d.reasons).join("; ")}` : ""}`;
    case "triage":
      return `triage: ${str(d.mode).replace(/_/g, " ")} (${num(d.lines_changed)} lines changed)`;
    case "blame":
      return `blame check at base ${str(d.base_sha).slice(0, 8)}: ${strs(d.pr_caused).length} caused by this PR, ${strs(d.pre_existing).length} already failing`;
    case "quarantine_read":
      return `quarantined reader: ${strs(d.files).length} file hint(s), ${strs(d.test_ids).length} test hint(s), ${num(d.dropped)} dropped`;
    case "localized": {
      const top = objs(d.top)[0];
      return top
        ? `localized: top suspect ${str(top.file)}:${num(top.start_line)}${typeof top.function === "string" ? ` ${top.function}()` : ""}`
        : "localized: no suspects";
    }
    case "localize_llm_ranked":
      return `model re-ranked suspects: ${strs(d.ranking).slice(0, 3).join(", ")}`;
    case "run_queued":
      return "queued for a worker";
    case "run_started":
      return `worker started PR #${num(d.pr_number)} at head ${str(d.head_sha).slice(0, 8)}`;
    case "run_finished":
      return `run finished: ${str(d.outcome)}`;
    case "run_waiting":
      return `paused for ${str(d.for)} (${str(d.outcome)})`;
    case "approval_needed":
      return `needs approval: ${strs(d.reasons).join("; ")}`;
    case "tests_hang":
      return `${strs(d.tests).length} test(s) hang (stopped after ${num(d.per_test_timeout_s)} s each)`;
    case "head_moved":
      return `PR head moved to ${str(d.forge_head).slice(0, 8)}: stopping`;
    case "input_invalid":
      return `input invalid: ${str(d.reason)}`;
    case "report_post_failed":
      return `could not post ${str(d.kind)}: ${str(d.error)}`;
    case "paused":
      return "paused by an operator";
    case "resumed":
      return "resumed by an operator";
    case "approval_wait":
    case "approval_requested":
      return "waiting for a maintainer's approval";
    case "approval_granted":
      return `approved by ${str(d.approver)}`;
    case "approval_ignored":
      return `approval ignored: ${str(d.reason)}`;
    case "decision_merged":
      return `decision (${str(d.stage)}): caution ${num(d.rules)} → ${num(d.final)}${strs(d.reasons).length ? `: ${strs(d.reasons).join("; ")}` : ""}`;
    case "decision_fallback":
      return `decision layer unavailable at ${str(d.stage)} (${str(d.reason)}); rules only`;
    case "injection_scored":
      return `injection model: ${str(d.source).replace(/_/g, " ")} p=${num(d.p_injection).toFixed(2)}`;
    case "decision_disagreement":
      return `decider and rules disagree at ${str(d.stage)} (rules ${num(d.rules)}, decider ${num(d.decider)})`;
    case "proof_bundle":
      return `proof bundle ${str(d.bundle_sha256).slice(0, 12)}`;
    default:
      return e.kind.replace(/_/g, " ");
  }
}

export function summarize(runId: string, events: TraceEvent[], chainOk: boolean): RunDetail {
  const r: RunDetail = {
    runId,
    chainOk,
    stages: [],
    failing: [],
    flaky: [],
    preExisting: [],
    hanging: [],
    findings: [],
    localized: [],
    lanes: [],
    contract: [],
    verdicts: [],
    commentIds: [],
    llm: { calls: 0, tokens: 0, usd: 0, models: [], replayed: false },
    sandboxRuns: 0,
    timeline: [],
  };
  const stage = new Map<StageName, StageRow>();
  const byIntent = new Map<string, GatewayVerdict>();
  let inStage: StageName | undefined;
  for (const e of [...events].sort((a, b) => a.seq - b.seq)) {
    const d = e.data;
    const named = str(d.stage);
    if (e.kind === "stage_start" && isStage(named)) inStage = named;
    r.timeline.push({
      seq: e.seq,
      ts: e.ts,
      kind: e.kind,
      actor: e.actor,
      text: describe(e),
      stage: isStage(named) ? named : inStage,
      data: d,
    });
    switch (e.kind) {
      case "run_opened":
        r.pr = num(d.pr_number) || r.pr;
        r.repo = str(d.head_repo) || r.repo;
        r.headRef = str(d.head_ref) || undefined;
        r.baseRef = str(d.base_ref) || undefined;
        r.author = str(d.author) || undefined;
        r.headSha = str(d.head_sha) || undefined;
        r.baseSha = str(d.base_sha) || undefined;
        r.trigger = str(d.action) || undefined;
        r.startedAt = e.ts;
        break;
      case "run_started":
        r.pr = num(d.pr_number) || r.pr;
        r.headSha = str(d.head_sha) || r.headSha;
        r.startedAt = r.startedAt ?? e.ts;
        break;
      case "stage_start": {
        const s = str(d.stage);
        if (isStage(s)) {
          stage.set(s, { name: s, status: "active" });
          r.currentStage = s;
        }
        break;
      }
      case "stage_end": {
        const s = str(d.stage);
        if (isStage(s)) {
          const prev = stage.get(s);
          // A skipped or failed stage still emits stage_end; it must not turn into "done".
          if (prev?.status === "error" || prev?.status === "skipped") break;
          stage.set(s, { name: s, status: "done", durationMs: num(d.duration_ms) });
        }
        break;
      }
      case "stage_skipped": {
        const s = str(d.stage);
        if (isStage(s)) stage.set(s, { name: s, status: "skipped", note: str(d.reason) });
        break;
      }
      case "stage_error": {
        const s = str(d.stage);
        if (isStage(s)) stage.set(s, { name: s, status: "error", note: str(d.error) });
        break;
      }
      case "budgets":
        r.budgets = {
          usd: num(d.usd),
          tokens: num(d.tokens),
          attempts: num(d.attempts),
          wallTimeS: num(d.wall_time_s),
          diffLines: num(d.diff_lines),
        };
        break;
      case "risk":
        r.risk = { level: str(d.level), reasons: strs(d.reasons) };
        break;
      case "triage":
        r.mode = str(d.mode) || undefined;
        break;
      case "injection_flagged":
        r.findings.push({
          category: str(d.category),
          source: str(d.source),
          line: num(d.line),
          severe: d.severe === true,
        });
        break;
      case "sandbox_run":
        r.sandboxRuns += 1;
        break;
      case "tests_at_head":
        r.testsAtHead = { passed: num(d.passed), failed: strs(d.failed).length };
        break;
      case "reproduced":
        r.failing = strs(d.failing);
        r.flaky = strs(d.flaky);
        break;
      case "blame":
        r.preExisting = strs(d.pre_existing);
        break;
      case "tests_hang":
        r.hanging = strs(d.tests);
        break;
      case "tests_frozen":
        r.frozenFiles = num(d.files);
        break;
      case "localized":
        r.localized = objs(d.top).map((t) => ({
          file: str(t.file),
          fn: typeof t.function === "string" ? t.function : null,
          startLine: num(t.start_line),
          endLine: num(t.end_line),
          reasons: strs(t.reasons),
        }));
        break;
      case "repair_attempt":
        r.lanes.push({
          lane: num(d.lane, num(d.attempt) - 1),
          attempt: num(d.attempt),
          files: strs(d.files),
          diffLines: num(d.diff_lines),
          passed: d.failing_tests_pass === true,
          reason: str(d.reason),
        });
        break;
      case "escalated":
        r.escalated = str(d.reason) || "first candidate failed";
        break;
      case "candidate_selected":
        r.winner = typeof d.winner === "number" ? d.winner : undefined;
        for (const res of objs(d.results)) {
          const lane = r.lanes.find((l) => l.lane === num(res.lane, -1));
          if (lane && !lane.reason) lane.reason = str(res.reason);
        }
        break;
      case "contract":
        r.contract = objs(d.conditions).map((c) => ({
          rule: str(c.rule),
          verdict: str(c.verdict),
          reason: str(c.reason),
        }));
        break;
      case "revert_check":
        r.revert = {
          passed: d.passed === true,
          unexercised: strs(d.unexercised),
          stillPassing: strs(d.still_passing),
        };
        break;
      case "gateway_verdict": {
        const v: GatewayVerdict = {
          kind: str(d.kind),
          verdict: str(d.verdict),
          rules: strs(d.rules),
          reasons: strs(d.reasons),
          intentId: str(d.intent_id),
        };
        r.verdicts.push(v);
        if (v.intentId) byIntent.set(v.intentId, v);
        break;
      }
      case "intent_executed": {
        const res = obj(d.result);
        const v = byIntent.get(str(d.intent_id));
        if (str(d.kind) === "push_commit") {
          r.pushedCommit = str(res.commit) || r.pushedCommit;
          if (v) v.executed = `commit ${str(res.commit).slice(0, 12)}`;
        } else if (str(d.kind) === "post_comment") {
          if (typeof res.comment_id === "number") r.commentIds.push(res.comment_id);
          if (v) v.executed = "comment posted";
        } else if (str(d.kind) === "set_status") {
          r.statusSet = str(res.state) || r.statusSet;
          if (v) v.executed = `status ${str(res.state)}`;
        } else if (v) {
          v.executed = "done";
        }
        break;
      }
      case "intent_lapsed": {
        const v = byIntent.get(str(d.intent_id));
        if (v) v.lapsed = str(d.reason);
        break;
      }
      case "approval_wait":
      case "approval_requested":
        r.approval = { state: "waiting" };
        break;
      case "approval_granted":
        r.approval = { state: "granted", approver: str(d.approver) };
        break;
      case "approval_ignored":
        if (r.approval?.state !== "granted")
          r.approval = { state: "waiting", approver: str(d.approver), reason: str(d.reason) };
        break;
      case "llm_call": {
        r.llm.calls += 1;
        r.llm.tokens += num(d.input_tokens) + num(d.output_tokens);
        r.llm.usd = Math.round((r.llm.usd + num(d.usd)) * 1e6) / 1e6;
        r.llm.replayed = r.llm.replayed || d.replayed === true;
        const m = str(d.model);
        if (m && !r.llm.models.includes(m)) r.llm.models.push(m);
        break;
      }
      case "outcome":
        r.outcome = str(d.outcome) || r.outcome;
        r.detail = str(d.detail) || r.detail;
        r.refusal = str(d.refusal) || r.refusal;
        break;
      case "proof_bundle":
        r.proofSha = str(d.bundle_sha256) || undefined;
        break;
      case "killed":
        r.outcome = "KILLED";
        r.killed = {
          level: str(d.level),
          latencyMs: num(d.latency_ms),
          containers: num(d.containers_killed),
        };
        r.finishedAt = e.ts;
        break;
      case "run_finished":
        r.outcome = r.outcome ?? (str(d.outcome) || undefined);
        r.finishedAt = e.ts;
        break;
      default:
        break;
    }
  }
  const finished = r.finishedAt !== undefined || r.outcome !== undefined;
  // Every run passes through the approval node; show it only when the run really waited.
  r.stages = STAGES.filter((s) => s !== "approval" || r.approval !== undefined).map((s) => {
    const row = stage.get(s);
    if (row) return row.status === "active" && finished ? { ...row, status: "done" } : row;
    return { name: s, status: "pending" };
  });
  if (r.approval?.state === "waiting") {
    const row = r.stages.find((s) => s.name === "approval");
    if (row) row.status = "active";
  }
  return r;
}

const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;

/** What happened in one stage of this run, in plain words (mirrors the PR comment's steps). */
export function explainStage(d: RunDetail, s: StageName): string {
  const row = d.stages.find((x) => x.name === s);
  if (!row || row.status === "pending") return "Not reached in this run.";
  if (row.status === "skipped")
    return `Skipped${row.note ? ` (${row.note.replace(/_/g, " ")})` : ""}: the outcome was already decided.`;
  if (row.status === "error") return `Failed: ${row.note ?? "see the logs"}.`;
  switch (s) {
    case "trigger":
      return `A forge webhook (${d.trigger ?? "event"}) for head ${d.headSha?.slice(0, 12) ?? "?"} opened this run. The allowed actions were fixed from the event type, never by the model.`;
    case "ingest":
      return d.findings.length
        ? `The quarantined reader turned the PR into typed facts and flagged ${plural(d.findings.length, "steering attempt")}, which were ignored.`
        : "The quarantined reader turned the PR text into typed facts. No steering attempts were found.";
    case "triage":
      return `Decided ${d.mode ?? "a mode"}; risk ${d.risk?.level ?? "unknown"}${d.risk?.reasons.length ? ` (${d.risk.reasons.join("; ")})` : ""}.`;
    case "reproduce": {
      const t = d.testsAtHead;
      const parts = [
        t
          ? `Ran the full suite in a locked, network-less sandbox: ${t.passed} passed, ${t.failed} failed.`
          : "Ran the tests in the sandbox.",
      ];
      if (d.failing.length) parts.push(`${plural(d.failing.length, "test")} fail consistently.`);
      if (d.flaky.length) parts.push(`${plural(d.flaky.length, "test")} passed on rerun (flaky).`);
      if (d.preExisting.length)
        parts.push(`${plural(d.preExisting.length, "test")} already failed on the base branch.`);
      else if (d.failing.length) parts.push("The blame check shows this PR caused the failures.");
      if (d.hanging.length)
        parts.push(`${plural(d.hanging.length, "test")} hung and were stopped.`);
      if (d.frozenFiles)
        parts.push(`${plural(d.frozenFiles, "test file")} hash-frozen before any patch.`);
      return parts.join(" ");
    }
    case "localize":
      return d.localized.length
        ? `Ranked suspects from the PR diff and the failing tests' stack frames; top: ${d.localized[0]?.file}:${d.localized[0]?.startLine}${d.localized[0]?.fn ? ` ${d.localized[0].fn}()` : ""}.`
        : "Nothing to localize.";
    case "repair":
      return d.lanes.length
        ? `The model proposed ${plural(d.lanes.length, "candidate")}${d.escalated ? `; after the first failed (${d.escalated}) three lanes ran in parallel` : ""}. ${d.lanes.filter((l) => l.passed).length} made the failing tests pass.`
        : "No fix was attempted.";
    case "select": {
      const ok = d.contract.filter((c) => c.verdict === "ALLOW").length;
      if (!d.contract.length) return "No candidate reached verification.";
      return `${ok}/${d.contract.length} contract checks pass${d.revert ? `; revert check ${d.revert.passed ? "passed (the tests really exercise the fix)" : "failed"}` : ""}${d.winner !== undefined ? `; lane ${d.winner} chosen by the tests` : ""}.`;
    }
    case "gate_act": {
      const allowed = d.verdicts.filter((v) => v.verdict === "ALLOW").length;
      const denied = d.verdicts.length - allowed;
      return d.verdicts.length
        ? `The gateway checked ${plural(d.verdicts.length, "write")}: ${allowed} allowed, ${denied} denied${d.pushedCommit ? `; pushed ${d.pushedCommit.slice(0, 12)}` : ""}.`
        : "No write was proposed.";
    }
    case "report":
      return `Posted the evidence comment${d.statusSet ? ` and a ${d.statusSet} status` : ""}${d.proofSha ? `, and wrote a proof bundle (${d.proofSha.slice(0, 12)})` : ""}.`;
    case "approval":
      return d.approval?.state === "granted"
        ? `Approved by ${d.approval.approver}; the exact verified diff was pushed.`
        : "Waiting for a maintainer's /bugaboo approve comment.";
  }
}
