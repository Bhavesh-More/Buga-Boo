"use client";

import { useEffect, useState } from "react";

import type { KillFlag } from "@/components/Dashboard";
import { KillControls } from "@/components/KillControls";
import { Card, Dot, Empty, Pill } from "@/components/ui";
import type { Alert } from "@/lib/alerts";
import { STAGE_INFO, STAGES } from "@/lib/detail";
import { formatUsd } from "@/lib/runs";
import { type Health, modeLabel } from "@/lib/status";

type LedgerRun = {
  run_id: string;
  llm_calls: number;
  replayed_calls: number;
  input_tokens: number;
  output_tokens: number;
  usd: number;
  models: string[];
};

const GUARDS: [string, string][] = [
  ["One gateway, one token", "Only the gateway can write to the forge; the agent proposes."],
  ["Fixed action plan", "Allowed actions are chosen from the event type, never by the model."],
  ["Frozen tests", "Test files are hash-frozen before any patch; edits to them are refused."],
  ["Protected paths", "CI config, lockfiles and secrets are never written."],
  ["Tainted arguments", "URLs, shell commands and secret names from PR text never reach a write."],
  ["Commit-tied writes", "Every write is tied to the PR head; a new commit voids it."],
  ["Budgets", "Tokens, dollars, attempts, diff size and wall time are capped per run."],
  ["Approvals", "Risky fixes wait for a maintainer with write access to approve."],
];

const KILL_LEVELS: [string, string][] = [
  ["Pause", "Finish the current step, start no new one."],
  ["Kill", "Cancel every worker and container now; void pending writes."],
  ["Revoke", "Delete the forge token: nothing can write until bootstrap."],
];

export function AgentView({
  health,
  alerts,
  auditorUp,
  killFlag,
  connected,
  onResult,
  onOpenRun,
}: {
  health: Health | null;
  alerts: Alert[];
  auditorUp: boolean;
  killFlag: KillFlag;
  connected: boolean;
  onResult: (m: string) => void;
  onOpenRun: (id: string) => void;
}) {
  const [ledger, setLedger] = useState<LedgerRun[]>([]);
  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch("/api/ledger", { cache: "no-store" });
        const body = (await res.json()) as { runs?: LedgerRun[] };
        setLedger(body.runs ?? []);
      } catch {
        /* the cost card shows zeros */
      }
    })();
  }, []);
  const models = [...new Set(ledger.flatMap((r) => r.models))];
  const totals = ledger.reduce(
    (t, r) => ({
      calls: t.calls + r.llm_calls,
      replayed: t.replayed + r.replayed_calls,
      tokens: t.tokens + r.input_tokens + r.output_tokens,
      usd: t.usd + r.usd,
    }),
    { calls: 0, replayed: 0, tokens: 0, usd: 0 },
  );

  return (
    <section className="section">
      <header className="page-head">
        <div>
          <h1 className="page-title">Agent</h1>
          <p className="page-sub">
            A fixed nine-stage pipeline with agentic steps inside. The model never picks the next
            stage, never holds a token and never decides which fix ships: the tests do.
          </p>
        </div>
      </header>

      <div className="agent-grid">
        <Card title="Status" className="card-dark">
          <ul className="kv">
            <li>
              <span>Mode</span>
              <strong>{modeLabel(health?.mode)}</strong>
            </li>
            <li>
              <span>API</span>
              <strong>
                <Dot tone={health?.status === "ok" ? "good" : "bad"} />
                {health?.status ?? "unreachable"}
              </strong>
            </li>
            <li>
              <span>Event stream</span>
              <strong>
                <Dot tone={connected ? "good" : "bad"} />
                {connected ? "connected" : "offline"}
              </strong>
            </li>
            <li>
              <span>Redis</span>
              <strong>{health?.redis ?? "unknown"}</strong>
            </li>
            <li>
              <span>Forge token</span>
              <strong>{health?.forge_token ?? "unknown"}</strong>
            </li>
            <li>
              <span>Version</span>
              <strong>{health?.version ?? "unknown"}</strong>
            </li>
          </ul>
        </Card>

        <Card title="Model & cost">
          <p className="metric-row">
            <span>
              <strong>{totals.calls}</strong> calls
            </span>
            <span>
              <strong>{totals.replayed}</strong> replayed
            </span>
            <span>
              <strong>{totals.tokens.toLocaleString()}</strong> tokens
            </span>
            <span>
              <strong>{formatUsd(totals.usd)}</strong> total
            </span>
          </p>
          <p className="note">
            {models.length ? (
              <>
                Models used: <code>{models.join(", ")}</code>
              </>
            ) : (
              "No model calls recorded yet."
            )}
          </p>
          <p className="note">
            The model is used to read the PR safely, rank suspects and propose fixes. Replay mode
            serves recorded replies and needs no key.
          </p>
        </Card>

        <Card
          title="Independent auditor"
          aside={
            <Pill tone={auditorUp ? (alerts.length ? "bad" : "good") : "muted"}>
              {auditorUp ? (alerts.length ? `${alerts.length} alert(s)` : "all clear") : "offline"}
            </Pill>
          }
        >
          <p className="note">
            A separate process re-reads every trace and flags writes without an intent, writes after
            a kill, budget overruns, retried denials and broken hash chains.
          </p>
          {alerts.length === 0 ? (
            <Empty>{auditorUp ? "No alerts." : "The auditor is unreachable."}</Empty>
          ) : (
            <ul className="checks">
              {alerts.map((a) => (
                <li key={`${a.run_id}-${a.kind}-${a.seq}`}>
                  <Dot tone="bad" />
                  <code>{a.kind}</code>
                  <span>
                    <button type="button" className="link" onClick={() => onOpenRun(a.run_id)}>
                      {a.run_id}
                    </button>{" "}
                    seq {a.seq}: {a.detail}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="Kill switch"
          aside={
            killFlag ? (
              <Pill tone="bad">engaged: {killFlag.level}</Pill>
            ) : (
              <Pill tone="good">off</Pill>
            )
          }
        >
          <ul className="kv">
            {KILL_LEVELS.map(([k, v]) => (
              <li key={k}>
                <span>{k}</span>
                <strong className="kv-text">{v}</strong>
              </li>
            ))}
          </ul>
          <KillControls runId={null} onResult={onResult} />
          <p className="note">
            The browser can only tighten. Undo from a terminal: <code>uv run bb resume</code>.
          </p>
        </Card>
      </div>

      <h3 className="sub-title">How a run works</h3>
      <ol className="stage-cards">
        {STAGES.map((s, i) => (
          <li key={s} className={`stage-card accent-${i % 4}`}>
            <span className="stage-num">{i + 1}</span>
            <strong>{STAGE_INFO[s].title}</strong>
            <span>{STAGE_INFO[s].what}</span>
          </li>
        ))}
      </ol>

      <h3 className="sub-title">Guardrails enforced in code</h3>
      <div className="guard-grid">
        {GUARDS.map(([t, d]) => (
          <div key={t} className="card guard">
            <strong>{t}</strong>
            <p>{d}</p>
          </div>
        ))}
      </div>
    </section>
  );
}
