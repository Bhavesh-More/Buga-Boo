import { auditorBase, parseAlerts } from "@/lib/alerts";

export const dynamic = "force-dynamic";

/** Same-origin, read-only proxy for the auditor's alerts (the auditor runs in its own process). */
export async function GET(): Promise<Response> {
  try {
    const res = await fetch(`${auditorBase()}/alerts`, {
      cache: "no-store",
      signal: AbortSignal.timeout(3000),
    });
    if (!res.ok) return Response.json({ available: false, alerts: [] });
    return Response.json({ available: true, alerts: parseAlerts(await res.json()) });
  } catch {
    return Response.json({ available: false, alerts: [] });
  }
}
