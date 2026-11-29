"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { usePull } from "@/components/hooks";
import { KillControls } from "@/components/KillControls";
import { Conversation, DiffView, PrAbout } from "@/components/pr";
import { Card, Dot, Empty, Pill, TestList } from "@/components/ui";
import {
  explainStage,
  type RunDetail as Detail,
  STAGE_INFO,
  type StageStatus,
  summarize,
} from "@/lib/detail";
import {
  ago,
  branchLabel,
  duration,
  outcomeInfo,
  REFUSALS,
  shortSha,
  type Tone,
} from "@/lib/format";
import { href } from "@/lib/route";
import { formatUsd, parseEvent, type TraceEvent } from "@/lib/runs";

type RunRecord = { status?: string; outcome?: string | null; detail?: string | null };
type Tab = "overview" | "steps" | "conversation" | "logs";

function useRunDetail(runId: string, version: number) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [record, setRecord] = useState<RunRecord | null>(null);
  const [error, setError] = useState("");
  const latest = useRef(0);
  // Never drop a fetch in flight (a burst of live events would starve the view); the newest
  // response for this run wins. The parent remounts this view per run (key=runId).
  const load = useCallback(async () => {
    const ticket = ++latest.current;
    try {
      const res = await fetch(`/api/runs/${runId}`, { cache: "no-store" });
      const body = (await res.json()) as {
        run?: RunRecord | null;
        trace?: { chain_ok: boolean; events: unknown[] } | null;
        error?: string;
      };
      if (ticket !== latest.current) return;
      if (!res.ok) {
        setError(body.error ?? `HTTP ${res.status}`);
        return;
      }
      const events = (body.trace?.events ?? [])
        .map((e) => parseEvent(JSON.stringify(e)))
        .filter((e): e is TraceEvent => e !== null);
      setDetail(summarize(runId, events, body.trace?.chain_ok ?? false));
      setRecord(body.run ?? null);
      setError("");
    } catch {
      if (ticket === latest.current) setError("monitor could not reach the API");
    }
  }, [runId]);
  useEffect(() => {
    const first = setTimeout(() => void load(), 0);
    return () => clearTimeout(first);
  }, [load]);
  useEffect(() => {
    if (version === 0) return;
    const timer = setTimeout(() => void load(), 400);
    return () => clearTimeout(timer);
  }, [version, load]);
  return { detail: detail?.runId === runId ? detail : null, record, error };
}

const STAGE_TONE: Record<StageStatus, Tone> = {
  done: "good",
  active: "info",
  skipped: "muted",
  error: "bad",
  pending: "muted",
};

const ms = (v: number) => (v < 1000 ? `${v.toFixed(0)} ms` : `${(v / 1000).toFixed(1)} s`);

function Pipeline({ d }: { d: Detail }) {
  return (
    <ol className="pipeline" aria-label="Pipeline stages">
      {d.stages.map((s, i) => (
        <li key={s.name} className={`step step-${s.status}`} title={STAGE_INFO[s.name].what}>
          <span className="step-num">{s.status === "done" ? "✓" : i + 1}</span>
          <span className="step-name">{STAGE_INFO[s.name].title}</span>
          <span className="step-meta">
            {s.status === "done" && s.durationMs !== undefined
              ? ms(s.durationMs)
              : s.status === "pending"
                ? ""
                : s.status}
          </span>
          <Dot tone={STAGE_TONE[s.status]} />
        </li>
      ))}
    </ol>
  );
}

function OutcomeBanner({ d, record }: { d: Detail; record: RunRecord | null }) {
  const outcome = d.outcome ?? record?.outcome ?? undefined;
  const info = outcomeInfo(outcome, record?.status);
  const detail = d.detail ?? record?.detail ?? "";
  return (
    <div className={`banner banner-${info.tone}`}>
      <p className="eyebrow">Outcome</p>
      <p className="banner-title">{info.label}</p>
      <p className="banner-text">{detail || info.help}</p>
      {d.refusal ? (
        <p className="banner-text">
          <strong>Why: </strong>
          {REFUSALS[d.refusal] ?? d.refusal} <code>{d.refusal}</code>
        </p>
      ) : null}
      {d.approval ? (
        <p className="banner-text">
          {d.approval.state === "granted" ? (
            <>Approved by {d.approval.approver}; the verified diff was pushed.</>
          ) : (
            <>
              To approve, a user with write access comments on the PR:{" "}
              <code>/bugaboo approve {d.runId}</code>
              {d.approval.reason ? <> · last attempt ignored: {d.approval.reason}</> : null}
            </>
          )}
        </p>
      ) : null}
      {d.killed ? (
        <p className="banner-text">
          Stopped ({d.killed.level}) in {d.killed.latencyMs} ms · {d.killed.containers} container(s)
          killed · nothing written afterwards
        </p>
      ) : null}
    </div>
  );
}

function Tests({ d }: { d: Detail }) {
  return (
    <Card title="Tests" aside={d.frozenFiles ? <Pill>{d.frozenFiles} files frozen</Pill> : null}>
      {d.testsAtHead ? (
        <div className="kpis">
          <div>
            <strong>{d.testsAtHead.passed}</strong>
            <span>passed at head</span>
          </div>
          <div>
            <strong className={d.testsAtHead.failed ? "bad" : ""}>{d.testsAtHead.failed}</strong>
            <span>failed at head</span>
          </div>
          <div>
            <strong>{d.sandboxRuns}</strong>
            <span>sandbox runs</span>
          </div>
        </div>
      ) : (
        <Empty>Tests have not run yet.</Empty>
      )}
      {d.failing.length > 0 && (
        <>
          <p className="label">Reproduced failures (the bugs)</p>
          <TestList ids={d.failing} tone="bad" />
        </>
      )}
      {d.flaky.length > 0 && (
        <>
          <p className="label">Flaky (passed on rerun)</p>
          <TestList ids={d.flaky} tone="warn" />
        </>
      )}
      {d.preExisting.length > 0 && (
        <>
          <p className="label">Already failing on the base branch</p>
          <TestList ids={d.preExisting} tone="warn" />
        </>
      )}
      {d.hanging.length > 0 && (
        <>
          <p className="label">Hanging (stopped)</p>
          <TestList ids={d.hanging} tone="bad" />
        </>
      )}
    </Card>
  );
}

function Localized({ d }: { d: Detail }) {
  return (
    <Card title="Where the bug is">
      {d.localized.length === 0 ? (
        <Empty>Not localized (no fix needed, or the run stopped earlier).</Empty>
      ) : (
        <ol className="rank">
          {d.localized.map((l) => (
            <li key={`${l.file}-${l.startLine}`}>
              <code>
                {l.file}:{l.startLine}
                {l.endLine > l.startLine ? `–${l.endLine}` : ""}
              </code>
              {l.fn ? <span className="fn"> {l.fn}()</span> : null}
              <span className="reasons">
                {l.reasons.map((r) => r.replace(/_/g, " ")).join(" · ")}
              </span>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}

function Candidates({ d }: { d: Detail }) {
  return (
    <Card
      title="Fix candidates"
      aside={d.escalated ? <Pill tone="warn">escalated to 3 lanes</Pill> : null}
    >
      {d.lanes.length === 0 ? (
        <Empty>No fix was attempted.</Empty>
      ) : (
        <>
          {d.escalated ? <p className="note">First candidate failed: {d.escalated}</p> : null}
          <table className="grid">
            <thead>
              <tr>
                <th>Lane</th>
                <th>Files</th>
                <th>Lines</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {d.lanes.map((l) => (
                <tr key={l.attempt} className={d.winner === l.lane ? "winner" : ""}>
                  <td>
                    {l.lane}
                    {d.winner === l.lane ? <Pill tone="good">chosen</Pill> : null}
                  </td>
                  <td>
                    <code>{l.files.join(", ") || "no edit"}</code>
                  </td>
                  <td>{l.diffLines}</td>
                  <td className={l.passed ? "ok" : "bad"}>
                    {l.passed ? "failing tests pass" : l.reason || "rejected"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="note">The tests choose: the smallest diff that passes every check wins.</p>
        </>
      )}
    </Card>
  );
}

function Contract({ d }: { d: Detail }) {
  return (
    <Card title="Verification contract">
      {d.contract.length === 0 ? (
        <Empty>No candidate reached verification.</Empty>
      ) : (
        <ul className="checks">
          {d.contract.map((c) => (
            <li key={c.rule}>
              <Dot tone={c.verdict === "ALLOW" ? "good" : "bad"} />
              <code>{c.rule.replace(/^CONTRACT_/, "")}</code>
              <span>{c.reason}</span>
            </li>
          ))}
          {d.revert ? (
            <li>
              <Dot tone={d.revert.passed ? "good" : "bad"} />
              <code>REVERT</code>
              <span>
                {d.revert.passed
                  ? "the failing tests fail again without the fix"
                  : `tests pass without the fix${d.revert.unexercised.length ? `: ${d.revert.unexercised.join(", ")} not exercised` : ""}`}
              </span>
            </li>
          ) : null}
        </ul>
      )}
    </Card>
  );
}

function Gateway({ d }: { d: Detail }) {
  return (
    <Card title="Gateway decisions" aside={<Pill>only token holder</Pill>}>
      {d.verdicts.length === 0 ? (
        <Empty>No write was proposed.</Empty>
      ) : (
        <ul className="checks">
          {d.verdicts.map((v, i) => (
            <li key={`${v.intentId}-${i}`}>
              <Dot tone={v.lapsed ? "warn" : v.verdict === "ALLOW" ? "good" : "bad"} />
              <code>{v.kind}</code>
              <span>
                {v.verdict}
                {v.rules.length ? ` · ${v.rules.join(", ")}` : ""}
                {v.executed ? ` · ${v.executed}` : ""}
                {v.lapsed ? ` · lapsed: ${v.lapsed}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Model({ d }: { d: Detail }) {
  return (
    <Card title="Model & budget" aside={d.llm.replayed ? <Pill tone="info">replayed</Pill> : null}>
      <div className="kpis">
        <div>
          <strong>{d.llm.calls}</strong>
          <span>model calls</span>
        </div>
        <div>
          <strong>{d.llm.tokens.toLocaleString()}</strong>
          <span>tokens</span>
        </div>
        <div>
          <strong>{formatUsd(d.llm.usd)}</strong>
          <span>{d.budgets ? `of ${formatUsd(d.budgets.usd)}` : "cost"}</span>
        </div>
      </div>
      <p className="note">
        {d.llm.models.length ? (
          <>
            Model: <code>{d.llm.models.join(", ")}</code>
          </>
        ) : (
          "No model call: deterministic code decided this run."
        )}
      </p>
      {d.budgets ? (
        <p className="note">
          Budgets: {d.budgets.attempts} candidates · {d.budgets.diffLines} diff lines ·{" "}
          {d.budgets.tokens.toLocaleString()} tokens · {d.budgets.wallTimeS / 60} min
        </p>
      ) : null}
    </Card>
  );
}

function Safety({ d }: { d: Detail }) {
  return (
    <Card
      title="Safety"
      aside={
        d.risk ? (
          <Pill tone={d.risk.level === "low" ? "good" : "warn"}>{d.risk.level} risk</Pill>
        ) : null
      }
    >
      {d.findings.length === 0 && !d.risk?.reasons.length ? (
        <Empty>No injection attempts found; nothing risky touched.</Empty>
      ) : null}
      {d.findings.length > 0 ? (
        <>
          <p className="label">Ignored text that tried to steer the agent</p>
          <ul className="checks">
            {d.findings.map((f, i) => (
              <li key={i}>
                <Dot tone={f.severe ? "bad" : "warn"} />
                <code>{f.category}</code>
                <span>
                  {f.source.replace(/_/g, " ")}, line {f.line}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {d.risk?.reasons.length ? (
        <>
          <p className="label">Risk reasons</p>
          <ul className="plain">
            {d.risk.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </>
      ) : null}
      <p className="note">
        Trace chain{" "}
        <strong className={d.chainOk ? "ok" : "bad"}>{d.chainOk ? "verified" : "BROKEN"}</strong>
        {d.proofSha ? (
          <>
            {" "}
            · proof bundle <code>{d.proofSha.slice(0, 12)}</code>
          </>
        ) : null}
      </p>
    </Card>
  );
}

function Steps({ d }: { d: Detail }) {
  return (
    <ol className="story">
      {d.stages.map((s, i) => {
        const events = d.timeline.filter(
          (t) => t.stage === s.name && !["stage_start", "stage_end"].includes(t.kind),
        );
        return (
          <li key={s.name} className={`story-step story-${s.status}`}>
            <div className="story-rail">
              <span className="story-num">{s.status === "done" ? "✓" : i + 1}</span>
            </div>
            <div className="story-body card">
              <header className="card-head">
                <h3>
                  {STAGE_INFO[s.name].title}{" "}
                  <span className="muted">· {STAGE_INFO[s.name].what}</span>
                </h3>
                <span className="row-gap">
                  {s.durationMs !== undefined && s.status === "done" ? (
                    <span className="muted">{ms(s.durationMs)}</span>
                  ) : null}
                  <Pill tone={STAGE_TONE[s.status]}>{s.status}</Pill>
                </span>
              </header>
              <p className="story-text">{explainStage(d, s.name)}</p>
              {events.length > 0 ? (
                <ul className="story-events">
                  {events.slice(0, 12).map((t) => (
                    <li key={t.seq}>
                      <span className={`actor actor-${t.actor}`}>{t.actor}</span>
                      <span>{t.text}</span>
                    </li>
                  ))}
                  {events.length > 12 ? (
                    <li className="muted">…{events.length - 12} more in Logs</li>
                  ) : null}
                </ul>
              ) : null}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function RunLogs({ d }: { d: Detail }) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const rows = d.timeline.filter((t) =>
    `${t.kind} ${t.actor} ${t.text} ${t.stage ?? ""}`.toLowerCase().includes(q.toLowerCase()),
  );
  return (
    <Card
      title={`Run log · ${d.timeline.length} events`}
      aside={
        <span className="row-gap">
          <Pill tone={d.chainOk ? "good" : "bad"}>chain {d.chainOk ? "verified" : "BROKEN"}</Pill>
          <input
            className="search"
            placeholder="Filter: kind, actor, text…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            aria-label="Filter the log"
          />
        </span>
      }
    >
      <ol className="logtable">
        {rows.map((t) => (
          <li key={t.seq}>
            <button
              type="button"
              className="logrow"
              onClick={() => setOpen(open === t.seq ? null : t.seq)}
              aria-expanded={open === t.seq}
            >
              <span className="seq">{t.seq}</span>
              <span className="muted">{t.ts ? new Date(t.ts).toLocaleTimeString() : ""}</span>
              <span className={`actor actor-${t.actor}`}>{t.actor}</span>
              <code className="kind">{t.kind}</code>
              <span className="tl-text">{t.text}</span>
            </button>
            {open === t.seq ? <pre className="json">{JSON.stringify(t.data, null, 2)}</pre> : null}
          </li>
        ))}
      </ol>
    </Card>
  );
}

export function RunDetail({
  runId,
  version,
  active,
  onResult,
  navigate,
}: {
  runId: string;
  version: number;
  active: boolean;
  onResult: (m: string) => void;
  navigate: (to: string) => void;
}) {
  const [tab, setTab] = useState<Tab>("overview");
  const { detail: d, record, error } = useRunDetail(runId, version);
  const bundle = usePull(d?.repo, d?.pr, (d?.commentIds.length ?? 0) * 10 + (d?.outcome ? 1 : 0));
  if (error && !d)
    return (
      <Empty>
        Could not load {runId}: {error}
      </Empty>
    );
  if (!d) return <div className="skeleton" aria-busy="true" />;
  const pull = bundle.pull;
  const runComments = bundle.comments.filter((c) => d.commentIds.includes(c.id));
  return (
    <article className="detail" data-testid={`run-${runId}`}>
      <header className="detail-head">
        <div>
          <p className="eyebrow">
            <button
              type="button"
              className="link-plain"
              onClick={() => navigate(href({ view: "runs" }))}
            >
              Runs
            </button>{" "}
            / {runId}
          </p>
          <h2>{pull?.title ?? `Pull request #${d.pr ?? "?"}`}</h2>
          <p className="meta">
            PR{" "}
            <button
              type="button"
              className="link-plain strong"
              onClick={() => navigate(href({ view: "pulls", id: String(d.pr) }))}
            >
              #{d.pr}
            </button>{" "}
            · {branchLabel(d.headRef)} → {d.baseRef} · by {d.author ?? "?"} · head{" "}
            <code>{shortSha(d.headSha)}</code> · {d.trigger ?? "run"} {ago(d.startedAt)}
            {d.finishedAt ? ` · took ${duration(d.startedAt, d.finishedAt)}` : ""}
          </p>
        </div>
        <div className="detail-actions">
          {active ? <KillControls runId={runId} onResult={onResult} compact /> : null}
          {pull?.url ? (
            <a className="btn btn-primary" href={pull.url} target="_blank" rel="noreferrer">
              Open PR ↗
            </a>
          ) : null}
        </div>
      </header>
      <OutcomeBanner d={d} record={record} />
      <Pipeline d={d} />
      <div className="tabbar" role="tablist">
        {(
          [
            ["overview", "Overview"],
            ["steps", "Step by step"],
            ["conversation", `Conversation (${bundle.comments.length})`],
            ["logs", `Logs (${d.timeline.length})`],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            className={`subtab ${tab === id ? "subtab-on" : ""}`}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === "overview" && (
        <div className="detail-grid">
          <div className="span-2">
            <PrAbout pull={pull} files={bundle.files} statuses={bundle.statuses} compact />
          </div>
          <Tests d={d} />
          <Localized d={d} />
          <Candidates d={d} />
          <Contract d={d} />
          <Gateway d={d} />
          <Model d={d} />
          <div className="span-2">
            <Safety d={d} />
          </div>
          {runComments.length > 0 ? (
            <div className="span-2">
              <Conversation
                comments={runComments}
                bot={bundle.bot}
                highlight={d.commentIds}
                prUrl={pull?.url}
                title="What Bugaboo posted on the PR"
              />
            </div>
          ) : null}
        </div>
      )}
      {tab === "steps" && <Steps d={d} />}
      {tab === "conversation" && (
        <div className="stack">
          <Conversation
            comments={bundle.comments}
            bot={bundle.bot}
            highlight={d.commentIds}
            prUrl={pull?.url}
            title={`Conversation on PR #${d.pr ?? "?"}`}
          />
          <Card title="The PR's diff">
            <DiffView diff={bundle.diff} max={300} />
          </Card>
        </div>
      )}
      {tab === "logs" && <RunLogs d={d} />}
    </article>
  );
}
