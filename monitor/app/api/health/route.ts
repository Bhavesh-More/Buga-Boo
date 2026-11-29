import { apiBase, parseHealth } from "@/lib/status";

export const dynamic = "force-dynamic";

/** Same-origin proxy for GET /healthz, polled by the header. */
export async function GET(): Promise<Response> {
  try {
    const res = await fetch(`${apiBase()}/healthz`, {
      cache: "no-store",
      signal: AbortSignal.timeout(3000),
    });
    return Response.json({ health: parseHealth(await res.json()) });
  } catch {
    return Response.json({ health: null });
  }
}
