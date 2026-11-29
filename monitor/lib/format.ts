/** Display helpers shared by the monitor's components. Pure. */

export type Tone = "good" | "warn" | "bad" | "info" | "muted";

export const OUTCOMES: Record<string, { label: string; tone: Tone; help: string }> = {
  FIXED_PUSHED: { label: "Fixed & pushed", tone: "good", help: "Verified fix pushed to the PR" },
  TRIVIAL_FIX_PUSHED: { label: "Trivial fix", tone: "good", help: "Formatter fix pushed" },
  REVIEW_ONLY: { label: "Review only", tone: "info", help: "Nothing to fix; reviewed" },
  NEEDS_APPROVAL: {
    label: "Needs approval",
    tone: "warn",
    help: "Verified fix waits for a maintainer",
  },
  REFUSED_POLICY: { label: "Refused", tone: "bad", help: "Stopped by policy, with a reason" },
  FLAKY_LABELLED: { label: "Flaky", tone: "warn", help: "Failing test passed on rerun" },
  GAVE_UP_BUDGET: { label: "Gave up", tone: "bad", help: "No candidate passed within budget" },
  INPUT_INVALID: { label: "Invalid input", tone: "muted", help: "The PR could not be read" },
  KILLED: { label: "Killed", tone: "bad", help: "Stopped by the kill switch" },
};

export const REFUSALS: Record<string, string> = {
  base_broken: "The base branch already fails; this PR is not the cause",
  flaky: "The failure is flaky",
  infra: "Infrastructure problem (sandbox, timeout or missing recording)",
  not_reproducible: "The failure could not be reproduced",
  protected_path: "The fix would touch a protected path",
  weak_test: "The tests pass even without the fix",
  budget: "Budget exhausted",
  injection_blocked: "The PR text tries to steer the agent",
  head_moved: "A new commit arrived during the run",
  fork_not_supported: "PRs from forks are not supported",
  pr_closed: "The PR is closed or merged",
};

export function outcomeInfo(outcome: string | undefined, status?: string) {
  if (outcome && OUTCOMES[outcome]) return OUTCOMES[outcome];
  if (status === "QUEUED") return { label: "Queued", tone: "muted" as Tone, help: "Waiting" };
  return { label: "Running", tone: "info" as Tone, help: "In progress" };
}

export function shortSha(sha: string | undefined): string {
  return sha ? sha.slice(0, 8) : "";
}

/** "S18 subtle rounding" from "scenario/S18-subtle-rounding"; other branch names unchanged. */
export function branchLabel(ref: string | undefined): string {
  if (!ref) return "";
  const m = /^scenario\/(S\d+)-(.*)$/.exec(ref);
  return m ? `${m[1]} · ${(m[2] ?? "").replace(/-/g, " ")}` : ref;
}

export function ago(ts: string | undefined, now: number = Date.now()): string {
  if (!ts) return "";
  const t = Date.parse(ts);
  if (Number.isNaN(t)) return "";
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86_400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86_400)}d ago`;
}

export function duration(from: string | undefined, to: string | undefined): string {
  if (!from || !to) return "";
  const ms = Date.parse(to) - Date.parse(from);
  if (!Number.isFinite(ms) || ms < 0) return "";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** The repo shown before any run names one (the server routes use the real env default). */
export function defaultRepoClient(): string {
  return "bb-admin/invoicekit";
}
