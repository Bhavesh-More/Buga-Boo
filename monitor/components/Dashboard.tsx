"use client";

import { useEffect, useMemo, useReducer, useRef, useState } from "react";

import { AgentView } from "@/components/AgentView";
import { usePoll, useRoute } from "@/components/hooks";
import { KillControls } from "@/components/KillControls";
import { PullPage, PullsList } from "@/components/PullsView";
import { RunDetail } from "@/components/RunDetail";
import { Dot, Pill } from "@/components/ui";
import { LogsView, matches, OverviewView, rowOutcome, RunsList } from "@/components/views";
import type { Alert } from "@/lib/alerts";
import { defaultRepoClient } from "@/lib/format";
import type { Pull } from "@/lib/forge";
import { href, type View } from "@/lib/route";
import { empty, isActive, parseEvent, reduce, type TraceEvent } from "@/lib/runs";
import { type Health, modeLabel } from "@/lib/status";

export type RunRow = {
  run_id: string;
  repo: string;
  pr_number: number;
  head_ref: string;
  head_sha?: string;
  author: string;
  status: string;
  outcome?: string | null;
  detail?: string | null;
  created_at: string;
  finished_at?: string | null;
};

export type KillFlag = { level: string; run_id: string | null } | null;

const FEED_MAX = 1000;

function feedReducer(state: TraceEvent[], e: TraceEvent): TraceEvent[] {
  if (state.some((x) => x.run_id === e.run_id && x.seq === e.seq)) return state;
  return [e, ...state].slice(0, FEED_MAX);
}

const NAV: { view: View; label: string; icon: string }[] = [
  { view: "overview", label: "Overview", icon: "◧" },
  { view: "runs", label: "Runs", icon: "▶" },
  { view: "pulls", label: "Pull requests", icon: "⇄" },
  { view: "logs", label: "Logs", icon: "≡" },
  { view: "agent", label: "Agent", icon: "✦" },
];

export function Dashboard({ initialHealth }: { initialHealth: Health | null }) {
  const [live, dispatch] = useReducer(reduce, empty);
  const [feed, pushFeed] = useReducer(feedReducer, []);
  const [connected, setConnected] = useState(false);
  const [message, setMessage] = useState("");
  const [bump, setBump] = useState(0);
  const [route, navigate] = useRoute();
  const mainRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const source = new EventSource("/api/events");
    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false);
    source.addEventListener("trace", (msg: MessageEvent<string>) => {
      const event = parseEvent(msg.data);
      if (!event) return;
      dispatch(event);
      pushFeed(event);
      if (["run_opened", "outcome", "run_finished", "killed", "run_waiting"].includes(event.kind))
        setBump((b) => b + 1);
    });
    return () => source.close();
  }, []);

  useEffect(() => {
    mainRef.current?.scrollTo({ top: 0 });
  }, [route.view, route.id]);

  const health =
    usePoll<{ health: Health | null }>("/api/health", 5000, { health: initialHealth }).health ??
    null;
  const { runs } = usePoll<{ runs: RunRow[] }>("/api/runs", 10000, { runs: [] }, bump);
  const { pulls, available: forgeUp } = usePoll<{ pulls: Pull[]; available: boolean }>(
    "/api/pulls",
    15000,
    { pulls: [], available: false },
    bump,
  );
  const { alerts, available: auditorUp } = usePoll<{ alerts: Alert[]; available: boolean }>(
    "/api/alerts",
    4000,
    { alerts: [], available: false },
  );
  const killState = usePoll<{ engaged: KillFlag }>("/api/kill", 4000, { engaged: null }, bump);

  const rows = useMemo(() => {
    const known = new Set(runs.map((r) => r.run_id));
    // Only runs seen opening (they carry a PR number). Kill events also land in older runs'
    // traces; those must not appear as new "queued" runs before the API list knows them.
    const liveOnly: RunRow[] = live.order
      .filter((id) => !known.has(id) && (live.runs[id]?.pr ?? 0) > 0)
      .map((id) => ({
        run_id: id,
        repo: "",
        pr_number: live.runs[id]?.pr ?? 0,
        head_ref: "",
        author: "",
        status: "RUNNING",
        created_at: live.runs[id]?.updatedAt ?? new Date().toISOString(),
      }));
    return [...liveOnly, ...runs];
  }, [runs, live]);

  const latestByPr = useMemo(() => {
    const m = new Map<number, RunRow>();
    for (const r of rows) if (!m.has(r.pr_number)) m.set(r.pr_number, r);
    return m;
  }, [rows]);

  const running = rows.filter((r) => matches("active", r, live.runs[r.run_id])).length;
  const repo = rows.find((r) => r.repo)?.repo ?? defaultRepoClient();
  const currentRun = route.view === "runs" && route.id ? route.id : null;
  const currentRow = rows.find((r) => r.run_id === currentRun);
  const currentLive = currentRun ? live.runs[currentRun] : undefined;
  const runActive = currentLive
    ? isActive(currentLive)
    : currentRow
      ? !rowOutcome(currentRow) && currentRow.status === "RUNNING"
      : false;

  return (
    <div className="app">
      <aside className="sidebar" aria-label="Navigation">
        <div className="brand">
          <span className="logo" aria-hidden="true">
            b
          </span>
          <span>
            Bugaboo
            <small>CI-fix agent</small>
          </span>
        </div>
        <nav className="nav">
          {NAV.map((n) => (
            <a
              key={n.view}
              href={href({ view: n.view })}
              className={`nav-item ${route.view === n.view ? "nav-on" : ""}`}
              aria-current={route.view === n.view ? "page" : undefined}
            >
              <span className="nav-icon" aria-hidden="true">
                {n.icon}
              </span>
              {n.label}
              {n.view === "runs" && running > 0 ? <span className="count">{running}</span> : null}
              {n.view === "pulls" ? (
                <span className="count count-muted">
                  {pulls.filter((p) => p.state === "open").length}
                </span>
              ) : null}
              {n.view === "agent" && alerts.length > 0 ? (
                <span className="count count-bad">{alerts.length}</span>
              ) : null}
            </a>
          ))}
        </nav>
        <div className="side-foot">
          <p className="side-label">Repository</p>
          <p className="side-repo">
            <code>{repo}</code>
          </p>
          <div className="side-status">
            <Pill tone={health?.mode === "live" ? "warn" : "info"} testId="mode">
              {modeLabel(health?.mode)}
            </Pill>
            <span className="conn">
              <Dot tone={connected ? "good" : "bad"} />
              {connected ? "live" : "offline"}
            </span>
          </div>
          {killState.engaged ? (
            <p className="side-kill">
              <Dot tone="bad" /> Kill switch on ({killState.engaged.level})
            </p>
          ) : null}
          <KillControls runId={null} onResult={setMessage} compact />
        </div>
      </aside>

      <main className="main" ref={mainRef}>
        {killState.engaged ? (
          <div className="alert-bar" role="alert">
            <strong>Kill switch engaged</strong> ({killState.engaged.level},{" "}
            {killState.engaged.run_id ?? "all runs"}): new runs stop at once and nothing is written.
            Clear it from a terminal with <code>uv run bb resume</code>.
          </div>
        ) : null}
        {message ? (
          <div className={`toast ${message.includes("FAILED") ? "toast-bad" : ""}`} role="status">
            <span>{message}</span>
            <button type="button" className="btn btn-text" onClick={() => setMessage("")}>
              Dismiss
            </button>
          </div>
        ) : null}

        {route.view === "overview" && (
          <OverviewView
            rows={rows}
            live={live.runs}
            pulls={pulls}
            alerts={alerts}
            auditorUp={auditorUp}
            health={health}
            killFlag={killState.engaged}
            feed={feed}
            navigate={navigate}
          />
        )}
        {route.view === "runs" && !currentRun && (
          <RunsList rows={rows} live={live.runs} pulls={pulls} navigate={navigate} />
        )}
        {route.view === "runs" && currentRun && (
          <RunDetail
            key={currentRun}
            runId={currentRun}
            version={currentLive?.lastSeq ?? 0}
            active={runActive}
            onResult={setMessage}
            navigate={navigate}
          />
        )}
        {route.view === "pulls" && !route.id && (
          <PullsList pulls={pulls} latestByPr={latestByPr} forgeUp={forgeUp} navigate={navigate} />
        )}
        {route.view === "pulls" && route.id && (
          <PullPage
            key={route.id}
            repo={repo}
            number={Number(route.id)}
            runs={rows}
            navigate={navigate}
            bump={bump}
          />
        )}
        {route.view === "logs" && (
          <LogsView feed={feed} connected={connected} runFilter={route.id} navigate={navigate} />
        )}
        {route.view === "agent" && (
          <AgentView
            health={health}
            alerts={alerts}
            auditorUp={auditorUp}
            killFlag={killState.engaged}
            connected={connected}
            onResult={setMessage}
            onOpenRun={(id) => navigate(href({ view: "runs", id }))}
          />
        )}
      </main>
    </div>
  );
}
