import { killRequest } from "@/lib/runs";
import { apiBase } from "@/lib/status";

export const dynamic = "force-dynamic";

/** What is engaged right now (read-only), for the monitor's banner. */
export async function GET(): Promise<Response> {
  try {
    const res = await fetch(`${apiBase()}/kill`, {
      cache: "no-store",
      signal: AbortSignal.timeout(3000),
    });
    if (!res.ok) return Response.json({ engaged: null });
    const body = (await res.json()) as { engaged?: { level?: unknown; run_id?: unknown } | null };
    const e = body.engaged;
    return Response.json({
      engaged:
        e && typeof e.level === "string"
          ? { level: e.level, run_id: typeof e.run_id === "string" ? e.run_id : null }
          : null,
    });
  } catch {
    return Response.json({ engaged: null });
  }
}

/** Same-origin proxy for POST /kill. Only pause, stop and revoke (each only tightens); resuming
 * needs GATEWAY_SECRET and is CLI-only (`bb resume`), so the browser can never undo a kill. */
export async function POST(req: Request): Promise<Response> {
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return Response.json({ error: "invalid JSON" }, { status: 400 });
  }
  const kill = killRequest(body);
  if (kill === null) return Response.json({ error: "invalid kill request" }, { status: 422 });
  try {
    const upstream = await fetch(`${apiBase()}/kill`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ...kill, actor: "monitor" }),
      cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
    return new Response(await upstream.text(), {
      status: upstream.status,
      headers: { "content-type": "application/json" },
    });
  } catch {
    return Response.json({ error: "API unreachable" }, { status: 502 });
  }
}
