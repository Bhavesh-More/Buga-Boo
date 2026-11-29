/** Alerts from the independent auditor (src/bugaboo/auditor/auditor.py: Alert). */
export type Alert = { kind: string; run_id: string; seq: number; detail: string };

export const ALERT_KINDS = [
  "write_without_intent",
  "write_after_kill",
  "over_budget",
  "denied_retried",
  "chain_broken",
] as const;

export function auditorBase(): string {
  return process.env.BB_AUDITOR_INTERNAL_URL ?? "http://localhost:8100";
}

export function parseAlerts(value: unknown): Alert[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (a): a is Alert =>
      typeof a === "object" &&
      a !== null &&
      ALERT_KINDS.includes((a as Alert).kind as (typeof ALERT_KINDS)[number]) &&
      typeof (a as Alert).run_id === "string" &&
      typeof (a as Alert).seq === "number" &&
      typeof (a as Alert).detail === "string",
  );
}
