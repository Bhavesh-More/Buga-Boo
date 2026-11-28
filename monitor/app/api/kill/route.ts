import { killRequest } from "@/lib/runs";
import { apiBase } from "@/lib/status";

export const dynamic = "force-dynamic";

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
      body: JSON.stringify(kill),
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
