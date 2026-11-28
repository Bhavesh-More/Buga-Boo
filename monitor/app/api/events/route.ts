import { apiBase } from "@/lib/status";

export const dynamic = "force-dynamic";

/** Same-origin proxy for the API's SSE stream, so the browser never needs the API's address. */
export async function GET(req: Request): Promise<Response> {
  try {
    const upstream = await fetch(`${apiBase()}/events`, {
      headers: { accept: "text/event-stream" },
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
