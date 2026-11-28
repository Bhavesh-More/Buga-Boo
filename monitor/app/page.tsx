import { LiveEvents } from "@/components/LiveEvents";
import { apiBase, type Health, modeLabel, parseHealth } from "@/lib/status";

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
  return (
    <main>
      <header>
        <h1>Bugaboo monitor</h1>
        <span className={`mode mode-${health?.mode ?? "unknown"}`} data-testid="mode">
          {modeLabel(health?.mode)}
        </span>
      </header>
      <dl className="status">
        <dt>API</dt>
        <dd className={health?.status === "ok" ? "ok" : "bad"}>
          {health?.status ?? "unreachable"}
        </dd>
        <dt>Redis</dt>
        <dd>{health?.redis ?? "unknown"}</dd>
        <dt>Forge token</dt>
        <dd>{health?.forge_token ?? "unknown"}</dd>
        <dt>Version</dt>
        <dd>{health?.version ?? "unknown"}</dd>
      </dl>
      <button type="button" className="kill" disabled title="Kill switch lands in C26">
        Kill (not wired yet)
      </button>
      <LiveEvents />
    </main>
  );
}
