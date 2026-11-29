"use client";

import type { KillLevel } from "@/lib/runs";

export async function kill(level: KillLevel, runId: string | null): Promise<string> {
  try {
    const res = await fetch("/api/kill", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ level, run_id: runId }),
    });
    const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
    if (!res.ok) return `Kill failed (${res.status})`;
    const scope = runId ?? "all runs";
    if (body.credential === "REVOKE_FAILED")
      return `REVOKE FAILED: the forge token is NOT confirmed revoked. Nothing can write from here, but delete the token in Gitea by hand. (${String(body.level).toUpperCase()} engaged for ${scope})`;
    return `${String(body.level).toUpperCase()} engaged for ${scope} in ${String(body.latency_ms)} ms · ${String(body.cancelled_intents)} pending write(s) cancelled`;
  } catch {
    return "Kill failed: monitor could not reach the API";
  }
}

/** Pause / Kill (and Revoke, globally). Each only tightens; undoing needs `bb resume`. */
export function KillControls({
  runId,
  onResult,
  compact = false,
}: {
  runId: string | null;
  onResult: (m: string) => void;
  compact?: boolean;
}) {
  const press = (level: KillLevel) => async () => {
    if (level === "revoke" && !window.confirm("Revoke the forge token? Recovery needs bootstrap."))
      return;
    if (level === "stop" && runId === null && !window.confirm("Stop every run now?")) return;
    onResult(await kill(level, runId));
  };
  return (
    <span className={`kill-controls ${compact ? "compact" : ""}`}>
      <button type="button" className="btn btn-ghost" onClick={press("pause")}>
        Pause
      </button>
      <button
        type="button"
        className="btn btn-danger"
        onClick={press("stop")}
        data-testid={runId ? `kill-${runId}` : "kill-all"}
      >
        {runId ? "Kill run" : "Kill all"}
      </button>
      {runId === null && !compact ? (
        <button type="button" className="btn btn-text" onClick={press("revoke")}>
          Revoke token
        </button>
      ) : null}
    </span>
  );
}
