import { apiBase } from "@/lib/status";

export const dynamic = "force-dynamic";

/** Same-origin, read-only proxy for GET /ledger (per-run model calls, tokens and cost). */
export async function GET(): Promise<Response> {
  try {
    const res = await fetch(`${apiBase()}/ledger`, {
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) return Response.json({ runs: [] });
    return Response.json(await res.json());
  } catch {
    return Response.json({ runs: [] });
  }
}
