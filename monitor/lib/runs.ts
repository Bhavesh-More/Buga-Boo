/**
 * Folds the API's SSE trace events (see src/bugaboo/api/events.py) into one card per run:
 * current stage, candidate lanes, gateway verdicts, cost so far, kill state and outcome.
 * Pure and side-effect free, so it is unit-tested without a browser.
 */

export type TraceEvent = {
  run_id: string;
  seq: number;
  kind: string;
  actor: string;
  ts?: string;
  data: Record<string, unknown>;
};

export type Verdict = { kind: string; verdict: string; rules: string[] };
export type Lane = {
  attempt: number;
  lane: number;
  files: string[];
  diffLines: number;
  passed: boolean;
};

export type RunCard = {
  runId: string;
  pr?: number;
  stage: string;
  stagesDone: string[];
  lanes: Lane[];
  verdicts: Verdict[];
  tokens: number;
  usd: number;
  replayed: boolean;
  llmCalls: number;
  outcome?: string;
  detail?: string;
  refusal?: string;
  killed?: { level: string; latencyMs: number; containers: number };
  paused: boolean;
  cancelledIntents: number;
  lastSeq: number;
  updatedAt?: string;
};

export type State = { runs: Record<string, RunCard>; order: string[] };

export const empty: State = { runs: {}, order: [] };
export const MAX_RUNS = 20;

const str = (v: unknown, d = ""): string => (typeof v === "string" ? v : d);
const num = (v: unknown, d = 0): number => (typeof v === "number" && Number.isFinite(v) ? v : d);
const strs = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];

export function parseEvent(raw: string): TraceEvent | null {
  let v: unknown;
  try {
    v = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof v !== "object" || v === null) return null;
  const e = v as Record<string, unknown>;
  if (typeof e.run_id !== "string" || !/^run-[A-Za-z0-9-]{1,80}$/.test(e.run_id)) return null;
  if (typeof e.kind !== "string" || typeof e.seq !== "number") return null;
  const data = typeof e.data === "object" && e.data !== null ? e.data : {};
  return {
    run_id: e.run_id,
    seq: e.seq,
    kind: e.kind,
    actor: str(e.actor),
    ts: str(e.ts) || undefined,
    data: data as Record<string, unknown>,
  };
}

function fresh(runId: string): RunCard {
  return {
    runId,
    stage: "queued",
    stagesDone: [],
    lanes: [],
    verdicts: [],
    tokens: 0,
    usd: 0,
    replayed: false,
    llmCalls: 0,
    paused: false,
    cancelledIntents: 0,
    lastSeq: -1,
  };
}

function apply(card: RunCard, e: TraceEvent): RunCard {
  const d = e.data;
  const c: RunCard = { ...card, lastSeq: e.seq, updatedAt: e.ts ?? card.updatedAt };
  switch (e.kind) {
    case "run_opened":
    case "run_started":
      c.pr = num(d.pr_number, c.pr ?? 0) || c.pr;
      break;
    case "stage_start":
      c.stage = str(d.stage, c.stage);
      break;
    case "stage_end":
      if (!c.stagesDone.includes(str(d.stage))) c.stagesDone = [...c.stagesDone, str(d.stage)];
      break;
    case "repair_attempt":
      c.lanes = [
        ...c.lanes,
        {
          attempt: num(d.attempt),
          lane: num(d.lane, num(d.attempt) - 1),
          files: strs(d.files),
          diffLines: num(d.diff_lines),
          passed: d.failing_tests_pass === true,
        },
      ];
      break;
    case "gateway_verdict":
      c.verdicts = [
        ...c.verdicts,
        { kind: str(d.kind), verdict: str(d.verdict), rules: strs(d.rules) },
      ];
      break;
    case "llm_call":
      c.llmCalls += 1;
      c.tokens += num(d.input_tokens) + num(d.output_tokens);
      c.usd = Math.round((c.usd + num(d.usd)) * 1e6) / 1e6;
      c.replayed = c.replayed || d.replayed === true;
      break;
    case "outcome":
      c.outcome = str(d.outcome) || c.outcome;
      c.detail = str(d.detail) || c.detail;
      c.refusal = str(d.refusal) || c.refusal;
      break;
    case "run_finished":
      c.stage = "finished";
      c.outcome = c.outcome ?? (str(d.outcome) || undefined);
      break;
    case "paused":
      c.paused = true;
      break;
    case "resumed":
      c.paused = false;
      break;
    case "kill_engaged":
      c.cancelledIntents += strs(d.cancelled_intents).length;
      break;
    case "killed":
      c.stage = "killed";
      c.outcome = "KILLED";
      c.paused = false;
      c.killed = {
        level: str(d.level),
        latencyMs: num(d.latency_ms),
        containers: num(d.containers_killed),
      };
      break;
    default:
      break;
  }
  return c;
}

/** Apply one event. Duplicates and replays (seq not newer than seen) are ignored. */
export function reduce(state: State, e: TraceEvent): State {
  const card = state.runs[e.run_id] ?? fresh(e.run_id);
  if (e.seq <= card.lastSeq) return state;
  const runs = { ...state.runs, [e.run_id]: apply(card, e) };
  const order = [e.run_id, ...state.order.filter((r) => r !== e.run_id)];
  for (const dropped of order.slice(MAX_RUNS)) delete runs[dropped];
  return { runs, order: order.slice(0, MAX_RUNS) };
}

export function isActive(card: RunCard): boolean {
  return card.stage !== "finished" && card.stage !== "killed" && card.outcome === undefined;
}

export const KILL_LEVELS = ["pause", "stop", "revoke"] as const;
export type KillLevel = (typeof KILL_LEVELS)[number];

/** Validates what the browser may ask the kill proxy to send to the API. */
export function killRequest(value: unknown): { level: KillLevel; run_id: string | null } | null {
  if (typeof value !== "object" || value === null) return null;
  const v = value as Record<string, unknown>;
  const keys = Object.keys(v);
  if (keys.some((k) => k !== "level" && k !== "run_id")) return null;
  if (!KILL_LEVELS.includes(v.level as KillLevel)) return null;
  const runId = v.run_id ?? null;
  if (runId !== null && (typeof runId !== "string" || !/^run-[A-Za-z0-9-]{1,80}$/.test(runId)))
    return null;
  return { level: v.level as KillLevel, run_id: runId };
}

export function formatUsd(usd: number): string {
  return `$${usd.toFixed(4)}`;
}
