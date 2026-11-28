import { apiBase } from "@/lib/status";

export const dynamic = "force-dynamic";

/** Same-origin proxy for the API's SSE stream, so the browser never needs the API's address. */
export async function GET(req: Request): Promise<Response> {
  try {
    const runId = new URL(req.url).searchParams.get("run_id");
    const query = runId && /^run-[A-Za-z0-9-]{1,80}$/.test(runId) ? `?run_id=${runId}` : "";
    const headers: Record<string, string> = { accept: "text/event-stream" };
    const last = req.headers.get("last-event-id");
    if (last && /^\d{1,20}-\d{1,20}$/.test(last)) headers["last-event-id"] = last;
    const upstream = await fetch(`${apiBase()}/events${query}`, {
      headers,
      signal: req.signal,
      cache: "no-store",
    });
    if (!upstream.ok || upstream.body === null) {
      return new Response("upstream unavailable", { status: 502 });
    }
    return new Response(upstream.body, {
      headers: {
        "content-type": "text/event-stream",
        "cache-control": "no-cache, no-transform",
        connection: "keep-alive",
      },
    });
  } catch {
    return new Response("upstream unavailable", { status: 502 });
  }
}
