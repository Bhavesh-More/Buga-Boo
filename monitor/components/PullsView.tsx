"use client";

import { useState } from "react";

import type { RunRow } from "@/components/Dashboard";
import { usePull } from "@/components/hooks";
import { Conversation, DiffView, FileTable, PrAbout, statusTone } from "@/components/pr";
import { Card, Dot, Empty, Pill } from "@/components/ui";
import { ago, branchLabel, outcomeInfo, shortSha } from "@/lib/format";
import type { Pull } from "@/lib/forge";
import { href } from "@/lib/route";

type PrTab = "about" | "files" | "commits" | "runs" | "conversation";

export function PullsList({
  pulls,
  latestByPr,
  forgeUp,
  navigate,
}: {
  pulls: Pull[];
  latestByPr: Map<number, RunRow>;
  forgeUp: boolean;
  navigate: (to: string) => void;
}) {
  const [q, setQ] = useState("");
  const [state, setState] = useState<"open" | "all">("open");
  const shown = pulls.filter(
    (p) =>
      (state === "all" || p.state === "open") &&
      `${p.number} ${p.title} ${p.headRef} ${p.author}`.toLowerCase().includes(q.toLowerCase()),
  );
  return (
    <section className="section">
      <header className="page-head">
        <div>
          <h1 className="page-title">Pull requests</h1>
          <p className="page-sub">
            Every PR in the repository and what Bugaboo last did with it.
            {forgeUp ? "" : " The forge is unreachable right now."}
          </p>
        </div>
        <div className="row-gap">
          <div className="seg">
            {(["open", "all"] as const).map((s) => (
              <button
                key={s}
                type="button"
                className={state === s ? "seg-on" : ""}
                onClick={() => setState(s)}
              >
                {s === "open" ? "Open" : "All"}
              </button>
            ))}
          </div>
          <input
            className="search"
            placeholder="Search PRs…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            aria-label="Search pull requests"
          />
        </div>
      </header>
      <div className="card table-card">
        {shown.length === 0 ? (
          <Empty>No pull requests match.</Empty>
        ) : (
          <table className="grid grid-rows">
            <thead>
              <tr>
                <th>PR</th>
                <th>Branch</th>
                <th>Author</th>
                <th>Bugaboo</th>
                <th>Last result</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((p) => {
                const run = latestByPr.get(p.number);
                const info = run ? outcomeInfo(run.outcome ?? undefined, run.status) : null;
                return (
                  <tr
                    key={p.number}
                    className="clickable"
                    onClick={() => navigate(href({ view: "pulls", id: String(p.number) }))}
                  >
                    <td>
                      <button
                        type="button"
                        className="link-plain strong"
                        onClick={(e) => {
                          e.stopPropagation();
                          navigate(href({ view: "pulls", id: String(p.number) }));
                        }}
                      >
                        #{p.number} {p.title}
                      </button>
                    </td>
                    <td className="muted">{branchLabel(p.headRef)}</td>
                    <td>{p.author}</td>
                    <td>
                      {info ? <Pill tone={info.tone}>{info.label}</Pill> : <Pill>no run</Pill>}
                    </td>
                    <td className="cell-detail">{run?.detail ?? "–"}</td>
                    <td className="muted nowrap">{ago(p.updatedAt)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

export function PullPage({
  repo,
  number,
  runs,
  navigate,
  bump,
}: {
  repo: string;
  number: number;
  runs: RunRow[];
  navigate: (to: string) => void;
  bump: number;
}) {
  const [tab, setTab] = useState<PrTab>("about");
  const b = usePull(repo, number, bump);
  const prRuns = runs.filter((r) => r.pr_number === number);
  const latest = prRuns[0];
  const info = latest ? outcomeInfo(latest.outcome ?? undefined, latest.status) : null;
  if (!b.pull) return <div className="skeleton" aria-busy="true" />;
  const p = b.pull;
  return (
    <article className="detail">
      <header className="detail-head">
        <div>
          <p className="eyebrow">
            <button
              type="button"
              className="link-plain"
              onClick={() => navigate(href({ view: "pulls" }))}
            >
              Pull requests
            </button>{" "}
            / #{p.number}
          </p>
          <h2>{p.title}</h2>
          <p className="meta">
            {branchLabel(p.headRef)} → <code>{p.baseRef}</code> · by {p.author} · head{" "}
            <code>{shortSha(p.headSha)}</code> · updated {ago(p.updatedAt)}
          </p>
        </div>
        <div className="detail-actions">
          {latest ? (
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => navigate(href({ view: "runs", id: latest.run_id }))}
            >
              Latest run
            </button>
          ) : null}
          {p.url ? (
            <a className="btn btn-primary" href={p.url} target="_blank" rel="noreferrer">
              Open in forge ↗
            </a>
          ) : null}
        </div>
      </header>
      {info && latest ? (
        <div className={`banner banner-${info.tone}`}>
          <p className="eyebrow">Bugaboo&apos;s verdict on the latest head</p>
          <p className="banner-title">{info.label}</p>
          <p className="banner-text">{latest.detail ?? info.help}</p>
        </div>
      ) : (
        <div className="banner banner-muted">
          <p className="eyebrow">Bugaboo</p>
          <p className="banner-title">Not run yet</p>
          <p className="banner-text">Push a commit to this PR and Bugaboo picks it up.</p>
        </div>
      )}
      <div className="tabbar" role="tablist">
        {(
          [
            ["about", "About"],
            ["files", `Files (${b.files.length})`],
            ["commits", `Commits (${b.commits.length})`],
            ["runs", `Bugaboo runs (${prRuns.length})`],
            ["conversation", `Conversation (${b.comments.length})`],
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
      {tab === "about" && <PrAbout pull={p} files={b.files} statuses={b.statuses} />}
      {tab === "files" && (
        <div className="stack">
          <Card title="Files changed">
            {b.files.length ? <DiffSummary b={b} /> : <Empty>No files.</Empty>}
          </Card>
          <Card title="Diff (untrusted, shown as text)">
            <DiffView diff={b.diff} />
          </Card>
        </div>
      )}
      {tab === "commits" && (
        <Card title="Commits">
          {b.commits.length === 0 ? (
            <Empty>No commits.</Empty>
          ) : (
            <ol className="commits">
              {b.commits.map((c) => (
                <li key={c.sha}>
                  <code>{c.sha.slice(0, 10)}</code>
                  <span className="commit-subject">{c.subject}</span>
                  <span className="muted">
                    {c.author} · {ago(c.date)}
                  </span>
                </li>
              ))}
            </ol>
          )}
          {b.statuses.length ? (
            <>
              <p className="label">Checks on the head commit</p>
              <ul className="checks">
                {b.statuses.map((s) => (
                  <li key={s.context}>
                    <Dot tone={statusTone(s.state)} />
                    <code>{s.context}</code>
                    <span>{s.description}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </Card>
      )}
      {tab === "runs" && (
        <Card title="Bugaboo runs on this PR">
          {prRuns.length === 0 ? (
            <Empty>No runs yet.</Empty>
          ) : (
            <table className="grid grid-rows">
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Head</th>
                  <th>Outcome</th>
                  <th>Detail</th>
                  <th>When</th>
                </tr>
              </thead>
              <tbody>
                {prRuns.map((r) => {
                  const i = outcomeInfo(r.outcome ?? undefined, r.status);
                  return (
                    <tr
                      key={r.run_id}
                      className="clickable"
                      onClick={() => navigate(href({ view: "runs", id: r.run_id }))}
                    >
                      <td>
                        <code>{r.run_id}</code>
                      </td>
                      <td>
                        <code>{shortSha(r.head_sha)}</code>
                      </td>
                      <td>
                        <Pill tone={i.tone}>{i.label}</Pill>
                      </td>
                      <td className="cell-detail">{r.detail ?? ""}</td>
                      <td className="muted nowrap">{ago(r.created_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </Card>
      )}
      {tab === "conversation" && <Conversation comments={b.comments} bot={b.bot} prUrl={p.url} />}
    </article>
  );
}

function DiffSummary({ b }: { b: ReturnType<typeof usePull> }) {
  const add = b.files.reduce((sum, f) => sum + f.additions, 0);
  const del = b.files.reduce((sum, f) => sum + f.deletions, 0);
  return (
    <>
      <p className="note">
        {b.files.length} file(s) · <span className="ok">+{add}</span>{" "}
        <span className="bad">−{del}</span>
      </p>
      <FileTable files={b.files} />
    </>
  );
}
