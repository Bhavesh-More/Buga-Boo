import { Dashboard } from "@/components/Dashboard";
import { apiBase, type Health, parseHealth } from "@/lib/status";

export const dynamic = "force-dynamic";

async function fetchHealth(): Promise<Health | null> {
  try {
    const res = await fetch(`${apiBase()}/healthz`, {
      cache: "no-store",
      signal: AbortSignal.timeout(3000),
    });
    return parseHealth(await res.json());
  } catch {
    return null;
  }
}

export default async function Page() {
  const health = await fetchHealth();
  return <Dashboard initialHealth={health} />;
}
