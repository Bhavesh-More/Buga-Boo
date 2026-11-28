/** Shape of the API's GET /healthz body (see src/bugaboo/api/app.py: Health). */
export type Health = {
  status: string;
  mode: string;
  version: string;
  redis: string;
  forge_token: string;
};

export function apiBase(): string {
  return process.env.BB_API_INTERNAL_URL ?? "http://localhost:8000";
}

/** The monitor always labels the mode, so a replayed run is never mistaken for a live one. */
export function modeLabel(mode: string | undefined): string {
  if (mode === "replay") return "replay mode";
  if (mode === "live") return "live mode";
  return "unknown mode";
}

export function parseHealth(value: unknown): Health | null {
  if (typeof value !== "object" || value === null) return null;
  const v = value as Record<string, unknown>;
  const keys = ["status", "mode", "version", "redis", "forge_token"] as const;
  if (!keys.every((k) => typeof v[k] === "string")) return null;
  return v as unknown as Health;
}
