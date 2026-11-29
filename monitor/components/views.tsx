"use client";

import { useMemo, useState } from "react";

import type { KillFlag, RunRow } from "@/components/Dashboard";
import { Card, Dot, Empty, Pill } from "@/components/ui";
import type { Alert } from "@/lib/alerts";
import { describe } from "@/lib/detail";
import { ago, branchLabel, OUTCOMES, outcomeInfo, type Tone } from "@/lib/format";
import type { Pull } from "@/lib/forge";
import { href } from "@/lib/route";
import { formatUsd, isActive, type RunCard, type TraceEvent } from "@/lib/runs";
import type { Health } from "@/lib/status";

export type Filter = "all" | "active" | "fixed" | "approval" | "stopped";

export function rowOutcome(row: RunRow, live?: RunCard): string | undefined {
  return live?.outcome ?? row.outcome ?? undefined;
}

export function matches(f: Filter, row: RunRow, live?: RunCard): boolean {
  const o = rowOutcome(row, live);
  const running = live ? isActive(live) : row.status === "RUNNING" || row.status === "QUEUED";
  if (f === "all") return true;
  if (f === "active") return running && !o;
  if (f === "fixed") return o === "FIXED_PUSHED" || o === "TRIVIAL_FIX_PUSHED";
  if (f === "approval") return o === "NEEDS_APPROVAL";
  return ["REFUSED_POLICY", "KILLED", "GAVE_UP_BUDGET", "INPUT_INVALID"].includes(o ?? "");
}

const TONE_COLOR: Record<Tone, string> = {
  good: "var(--sky-wash)",
  warn: "var(--marigold)",
  bad: "var(--coral)",
  info: "var(--signal-blue)",
  muted: "rgba(0,0,0,0.18)",
};

// ---------------- Overview ----------------

export function OverviewView({
  rows,
  live,
  pulls,
  alerts,
  auditorUp,
  health,
  killFlag,
  feed,
  navigate,
}: {
  rows: RunRow[];
  live: Record<string, RunCard>;
  pulls: Pull[];
  alerts: Alert[];
  auditorUp: boolean;
  health: Health | null;
  killFlag: KillFlag;
  feed: TraceEvent[];
  navigate: (to: string) => void;
}) {
  const counts = useMemo(() => {
    const byOutcome = new Map<string, number>();
    let running = 0;
    for (const r of rows) {
      const o = rowOutcome(r, live[r.run_id]);
      if (o) byOutcome.set(o, (byOutcome.get(o) ?? 0) + 1);
      else if (matches("active", r, live[r.run_id])) running += 1;
    }
    return { byOutcome, running };
  }, [rows, live]);
  const fixed =
    (counts.byOutcome.get("FIXED_PUSHED") ?? 0) + (counts.byOutcome.get("TRIVIAL_FIX_PUSHED") ?? 0);
  const approval = counts.byOutcome.get("NEEDS_APPROVAL") ?? 0;
  const refused =
    (counts.byOutcome.get("REFUSED_POLICY") ?? 0) +
    (counts.byOutcome.get("KILLED") ?? 0) +
    (counts.byOutcome.get("GAVE_UP_BUDGET") ?? 0);
  const usd = Object.values(live).reduce((s, c) => s + c.usd, 0);
  const finished = rows.filter((r) => rowOutcome(r, live[r.run_id])).length;
  const openPulls = pulls.filter((p) => p.state === "open").length;
  const attention = rows
    .filter((r) => {
      const o = rowOutcome(r, live[r.run_id]);
      return o === "NEEDS_APPROVAL" || o === "REFUSED_POLICY" || o === "GAVE_UP_BUDGET";
    })
    .slice(0, 6);
  const runningNow = rows.filter((r) => matches("active", r, live[r.run_id])).slice(0, 5);
  const titleOf = (n: number) => pulls.find((p) => p.number === n)?.title;

  return (
    <section className="section">
      <header className="page-head">
        <div>
          <h1 className="page-title">Overview</h1>
          <p className="page-sub">
            Every push comes with a <span className="hl-sm">proof</span>. Every refusal comes with a
            reason.
          </p>
        </div>
      </header>

      <div className="stats">
        <button type="button" className="stat" onClick={() => navigate(href({ view: "runs" }))}>
          <p className="stat-label">Recent runs</p>
          <p className="stat-num">{rows.length}</p>
          <p className="stat-foot">{counts.running} running now</p>
        </button>
        <div className="stat stat-accent-good">
          <p className="stat-label">Fixed & pushed</p>
          <p className="stat-num">{fixed}</p>
          <p className="stat-foot">
            {finished ? Math.round((fixed / finished) * 100) : 0}% of finished runs
          </p>
        </div>
        <div className="stat stat-accent-warn">
          <p className="stat-label">Need approval</p>
          <p className="stat-num">{approval}</p>
          <p className="stat-foot">waiting for a maintainer</p>
        </div>
        <div className="stat">
          <p className="stat-label">Refused / stopped</p>
          <p className="stat-num">{refused}</p>
          <p className="stat-foot">each with a reason code</p>
        </div>
        <button type="button" className="stat" onClick={() => navigate(href({ view: "pulls" }))}>
          <p className="stat-label">Open PRs</p>
          <p className="stat-num">{openPulls}</p>
          <p className="stat-foot">{pulls.length} in total</p>
        </button>
        <button
          type="button"
          className="stat stat-dark"
          onClick={() => navigate(href({ view: "agent" }))}
        >
          <p className="stat-label">Auditor alerts</p>
          <p className="stat-num">{auditorUp ? alerts.length : "–"}</p>
          <p className="stat-foot">{auditorUp ? "independent process" : "unreachable"}</p>
        </button>
      </div>

      <div className="ov-grid">
        <Card title="Outcomes" aside={<span className="muted">{finished} finished runs</span>}>
          {finished === 0 ? (
            <Empty>No finished runs yet.</Empty>
          ) : (
            <>
              <div className="stackbar" role="img" aria-label="Outcome distribution">
                {[...counts.byOutcome.entries()].map(([o, n]) => (
                  <span
                    key={o}
                    title={`${OUTCOMES[o]?.label ?? o}: ${n}`}
                    style={{
                      width: `${(n / finished) * 100}%`,
                      background: TONE_COLOR[outcomeInfo(o).tone],
                    }}
                  />
                ))}
              </div>
              <ul className="legend">
                {[...counts.byOutcome.entries()]
                  .sort((a, b) => b[1] - a[1])
                  .map(([o, n]) => (
                    <li key={o}>
                      <span
                        className="swatch"
                        style={{ background: TONE_COLOR[outcomeInfo(o).tone] }}
                      />
                      <span>{OUTCOMES[o]?.label ?? o}</span>
                      <strong>{n}</strong>
                    </li>
                  ))}
              </ul>
            </>
          )}
        </Card>

        <Card
          title="Needs attention"
          aside={<Pill tone={attention.length ? "warn" : "good"}>{attention.length}</Pill>}
        >
          {killFlag ? (
            <p className="attn attn-bad">
              <Dot tone="bad" /> Kill switch engaged ({killFlag.level}): runs stop at once. Clear
              with <code>uv run bb resume</code>.
            </p>
          ) : null}
          {alerts.length ? (
            <p className="attn attn-bad">
              <Dot tone="bad" /> {alerts.length} auditor alert(s): see Agent.
            </p>
          ) : null}
          {attention.length === 0 && !killFlag && !alerts.length ? (
            <Empty>Nothing needs you right now.</Empty>
          ) : (
            <ul className="mini-list">
              {attention.map((r) => {
                const info = outcomeInfo(rowOutcome(r, live[r.run_id]), r.status);
                return (
                  <li key={r.run_id}>
                    <button
                      type="button"
                      className="mini-row"
                      onClick={() => navigate(href({ view: "runs", id: r.run_id }))}
                    >
                      <span>
                        <strong>#{r.pr_number}</strong>{" "}
                        {titleOf(r.pr_number) ?? branchLabel(r.head_ref)}
                      </span>
                      <Pill tone={info.tone}>{info.label}</Pill>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card
          title="Running now"
          aside={<Pill tone={runningNow.length ? "info" : "muted"}>{runningNow.length}</Pill>}
        >
          {runningNow.length === 0 ? (
            <Empty>Idle. Push to a PR and a run starts within seconds.</Empty>
          ) : (
            <ul className="mini-list">
              {runningNow.map((r) => (
                <li key={r.run_id}>
                  <button
                    type="button"
                    className="mini-row"
                    onClick={() => navigate(href({ view: "runs", id: r.run_id }))}
                  >
                    <span>
                      <Dot tone="info" />
                      <strong>#{r.pr_number}</strong> {titleOf(r.pr_number) ?? ""}
                    </span>
                    <span className="muted">{live[r.run_id]?.stage ?? "queued"}…</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card title="System">
          <ul className="kv">
            <li>
              <span>Mode</span>
              <strong>{health?.mode ?? "unknown"}</strong>
            </li>
            <li>
              <span>API</span>
              <strong>
                <Dot tone={health?.status === "ok" ? "good" : "bad"} />
                {health?.status ?? "unreachable"}
              </strong>
            </li>
            <li>
              <span>Forge token</span>
              <strong>{health?.forge_token ?? "unknown"}</strong>
            </li>
            <li>
              <span>Model cost (this session)</span>
              <strong>{formatUsd(usd)}</strong>
            </li>
          </ul>
        </Card>

        <Card
          title="Recent runs"
          className="span-2"
          aside={
            <button
              type="button"
              className="btn btn-text"
              onClick={() => navigate(href({ view: "runs" }))}
            >
              All runs →
            </button>
          }
        >
          <RunsTable rows={rows.slice(0, 8)} live={live} pulls={pulls} navigate={navigate} />
        </Card>

        <Card
          title="Live activity"
          className="span-2"
          aside={
            <button
              type="button"
              className="btn btn-text"
              onClick={() => navigate(href({ view: "logs" }))}
            >
              Open logs →
            </button>
          }
        >
          {feed.length === 0 ? (
            <Empty>No events yet.</Empty>
          ) : (
            <ol className="feed">
              {feed.slice(0, 12).map((e) => (
                <li key={`${e.run_id}-${e.seq}`}>
                  <span className="muted nowrap">
                    {e.ts ? new Date(e.ts).toLocaleTimeString() : ""}
                  </span>
                  <span className={`actor actor-${e.actor}`}>{e.actor}</span>
                  <span className="tl-text">{describe(e)}</span>
                  <button
                    type="button"
                    className="link"
                    onClick={() => navigate(href({ view: "runs", id: e.run_id }))}
                  >
                    {e.run_id.slice(-8)}
                  </button>
                </li>
              ))}
            </ol>
          )}
        </Card>
      </div>
    </section>
  );
}

// ---------------- Runs ----------------

export function RunsTable({
  rows,
  live,
  pulls,
  navigate,
}: {
  rows: RunRow[];
  live: Record<string, RunCard>;
  pulls: Pull[];
  navigate: (to: string) => void;
}) {
  if (rows.length === 0) return <Empty>No runs yet. Open or push to a pull request.</Empty>;
  return (
    <table className="grid grid-rows">
      <thead>
        <tr>
          <th>Pull request</th>
          <th>Scenario / branch</th>
          <th>Status</th>
          <th>Result</th>
          <th>Started</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => {
          const l = live[r.run_id];
          const o = rowOutcome(r, l);
          const info = outcomeInfo(o, r.status);
          const running = !o && (l ? isActive(l) : r.status !== "FINISHED");
          const title = pulls.find((p) => p.number === r.pr_number)?.title;
          return (
            <tr
              key={r.run_id}
              className="clickable"
              onClick={() => navigate(href({ view: "runs", id: r.run_id }))}
            >
              <td>
                <button
                  type="button"
                  className="link-plain strong"
                  onClick={(e) => {
                    e.stopPropagation();
                    navigate(href({ view: "runs", id: r.run_id }));
                  }}
                >
                  #{r.pr_number} {title ?? ""}
                </button>
              </td>
              <td className="muted">{branchLabel(r.head_ref)}</td>
              <td>
                <Pill tone={info.tone}>{running && l ? `${l.stage}…` : info.label}</Pill>
              </td>
              <td className="cell-detail">{r.detail ?? (running ? "in progress" : "")}</td>
              <td className="muted nowrap">{ago(r.created_at)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "active", label: "Running" },
  { id: "fixed", label: "Fixed" },
  { id: "approval", label: "Needs approval" },
  { id: "stopped", label: "Refused / stopped" },
];

export function RunsList({
  rows,
  live,
  pulls,
  navigate,
}: {
  rows: RunRow[];
  live: Record<string, RunCard>;
  pulls: Pull[];
  navigate: (to: string) => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const [q, setQ] = useState("");
  const shown = rows.filter(
    (r) =>
      matches(filter, r, live[r.run_id]) &&
      `${r.pr_number} ${r.head_ref} ${r.run_id} ${r.detail ?? ""} ${pulls.find((p) => p.number === r.pr_number)?.title ?? ""}`
        .toLowerCase()
        .includes(q.toLowerCase()),
  );
  return (
    <section className="section">
      <header className="page-head">
        <div>
          <h1 className="page-title">Runs</h1>
          <p className="page-sub">Each run is one PR head through the nine-stage pipeline.</p>
        </div>
        <input
          className="search"
          placeholder="Search runs…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          aria-label="Search runs"
        />
      </header>
      <div className="filters">
        {FILTERS.map((f) => (
          <button
            key={f.id}
            type="button"
            className={`chip ${filter === f.id ? "chip-on" : ""}`}
            onClick={() => setFilter(f.id)}
          >
            {f.label}
            <span className="chip-count">
              {rows.filter((r) => matches(f.id, r, live[r.run_id])).length}
            </span>
          </button>
        ))}
      </div>
      <div className="card table-card">
        <RunsTable rows={shown} live={live} pulls={pulls} navigate={navigate} />
      </div>
    </section>
  );
}

// ---------------- Logs ----------------

export function LogsView({
  feed,
  connected,
  runFilter,
  navigate,
}: {
  feed: TraceEvent[];
  connected: boolean;
  runFilter?: string;
  navigate: (to: string) => void;
}) {
  const [q, setQ] = useState("");
  const [actor, setActor] = useState("all");
  const [open, setOpen] = useState<string | null>(null);
  const actors = ["all", ...new Set(feed.map((e) => e.actor))];
  const rows = feed.filter(
    (e) =>
      (!runFilter || e.run_id === runFilter) &&
      (actor === "all" || e.actor === actor) &&
      `${e.kind} ${e.run_id} ${describe(e)}`.toLowerCase().includes(q.toLowerCase()),
  );
  return (
    <section className="section">
      <header className="page-head">
        <div>
          <h1 className="page-title">Logs</h1>
          <p className="page-sub">
            Every event from every run, as it happens: the same hash-chained trace the auditor
            reads.{" "}
            <span className="row-gap">
              <Dot tone={connected ? "good" : "bad"} />
              {connected ? "streaming" : "offline"}
            </span>
          </p>
        </div>
        <div className="row-gap">
          {runFilter ? (
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => navigate(href({ view: "logs" }))}
            >
              {runFilter.slice(-8)} ✕
            </button>
          ) : null}
          <select
            className="search"
            value={actor}
            onChange={(e) => setActor(e.target.value)}
            aria-label="Actor"
          >
            {actors.map((a) => (
              <option key={a} value={a}>
                {a === "all" ? "All actors" : a}
              </option>
            ))}
          </select>
          <input
            className="search"
            placeholder="Filter events…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            aria-label="Filter events"
          />
        </div>
      </header>
      <div className="card table-card">
        {rows.length === 0 ? (
          <Empty>No events yet. They appear here live as runs progress.</Empty>
        ) : (
          <ol className="logtable">
            {rows.slice(0, 500).map((e) => {
              const key = `${e.run_id}-${e.seq}`;
              return (
                <li key={key}>
                  <button
                    type="button"
                    className="logrow logrow-wide"
                    onClick={() => setOpen(open === key ? null : key)}
                    aria-expanded={open === key}
                  >
                    <span className="muted nowrap">
                      {e.ts ? new Date(e.ts).toLocaleTimeString() : ""}
                    </span>
                    <span className="seq">{e.run_id.slice(-8)}</span>
                    <span className={`actor actor-${e.actor}`}>{e.actor}</span>
                    <code className="kind">{e.kind}</code>
                    <span className="tl-text">{describe(e)}</span>
                  </button>
                  {open === key ? (
                    <div className="logopen">
                      <pre className="json">{JSON.stringify(e.data, null, 2)}</pre>
                      <button
                        type="button"
                        className="btn btn-ghost"
                        onClick={() => navigate(href({ view: "runs", id: e.run_id }))}
                      >
                        Open run
                      </button>
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </section>
  );
}
