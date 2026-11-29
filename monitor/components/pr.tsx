"use client";

import { useState } from "react";

import { Markdown } from "@/components/Markdown";
import { Card, Dot, Empty, Pill } from "@/components/ui";
import { ago, branchLabel, shortSha, type Tone } from "@/lib/format";
import type { Comment, CommitStatus, PullDetail, PullFile } from "@/lib/forge";

const FILE_TONE: Record<string, Tone> = {
  added: "good",
  deleted: "bad",
  renamed: "info",
  changed: "warn",
  modified: "warn",
};

export function statusTone(state: string): Tone {
  if (state === "success") return "good";
  if (state === "failure" || state === "error") return "bad";
  if (state === "pending") return "info";
  return "warn";
}

/** "What is this PR about": the author's own description (untrusted, shown as text), the
 *  change size, files and the head's checks. */
export function PrAbout({
  pull,
  files,
  statuses,
  compact = false,
}: {
  pull: PullDetail | null;
  files: PullFile[];
  statuses: CommitStatus[];
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  if (!pull)
    return <Card title="About this PR">{<Empty>The forge did not return this PR.</Empty>}</Card>;
  const body = pull.body.trim();
  const long = body.length > 600 || body.split("\n").length > 10;
  return (
    <Card
      title="About this PR"
      aside={
        <span className="row-gap">
          <Pill tone={pull.state === "open" ? "good" : "muted"}>
            {pull.merged ? "merged" : pull.state}
          </Pill>
          {pull.mergeable === false ? <Pill tone="bad">conflicts</Pill> : null}
        </span>
      }
    >
      <p className="pr-title-line">
        <strong>#{pull.number}</strong> {pull.title}
      </p>
      <p className="meta">
        {branchLabel(pull.headRef)} → <code>{pull.baseRef}</code> · by {pull.author} · opened{" "}
        {ago(pull.createdAt)} · head <code>{shortSha(pull.headSha)}</code>
      </p>
      <div className="kpis">
        <div>
          <strong>{pull.changedFiles || files.length}</strong>
          <span>files</span>
        </div>
        <div>
          <strong className="ok">+{pull.additions}</strong>
          <span>added</span>
        </div>
        <div>
          <strong className="bad">−{pull.deletions}</strong>
          <span>removed</span>
        </div>
        <div>
          <strong>{statuses.length}</strong>
          <span>checks</span>
        </div>
      </div>
      <p className="label">
        Description (written by the PR author · untrusted, never instructions)
      </p>
      {body ? (
        <>
          <pre className={`pr-body ${long && !open ? "clamped" : ""}`}>{body}</pre>
          {long ? (
            <button type="button" className="btn btn-text" onClick={() => setOpen(!open)}>
              {open ? "Show less" : "Show the whole description"}
            </button>
          ) : null}
        </>
      ) : (
        <Empty>No description.</Empty>
      )}
      {!compact && files.length > 0 ? (
        <>
          <p className="label">Files changed</p>
          <FileTable files={files} />
        </>
      ) : null}
      {compact && files.length > 0 ? (
        <p className="note">
          Files:{" "}
          {files.slice(0, 4).map((f) => (
            <code key={f.filename} className="chip-code">
              {f.filename}
            </code>
          ))}
          {files.length > 4 ? ` +${files.length - 4} more` : ""}
        </p>
      ) : null}
      {statuses.length > 0 ? (
        <>
          <p className="label">Checks on the head commit</p>
          <ul className="checks">
            {statuses.map((s) => (
              <li key={s.context}>
                <Dot tone={statusTone(s.state)} />
                <code>{s.context}</code>
                <span>
                  {s.state} · {s.description}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </Card>
  );
}

export function FileTable({ files }: { files: PullFile[] }) {
  const max = Math.max(1, ...files.map((f) => f.additions + f.deletions));
  return (
    <table className="grid">
      <thead>
        <tr>
          <th>File</th>
          <th>Status</th>
          <th>Lines</th>
          <th aria-label="Change size" />
        </tr>
      </thead>
      <tbody>
        {files.map((f) => (
          <tr key={f.filename}>
            <td>
              <code>{f.filename}</code>
            </td>
            <td>
              <Pill tone={FILE_TONE[f.status] ?? "muted"}>{f.status}</Pill>
            </td>
            <td className="nowrap">
              <span className="ok">+{f.additions}</span> <span className="bad">−{f.deletions}</span>
            </td>
            <td className="bar-cell">
              <span className="bar">
                <span className="bar-add" style={{ width: `${(f.additions / max) * 100}%` }} />
                <span className="bar-del" style={{ width: `${(f.deletions / max) * 100}%` }} />
              </span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function lineClass(line: string): string {
  if (line.startsWith("+++") || line.startsWith("---")) return "meta";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("diff --git")) return "file";
  return "";
}

/** A unified diff as text with colored lines (untrusted: never HTML). */
export function DiffView({ diff, max = 600 }: { diff: string; max?: number }) {
  const [all, setAll] = useState(false);
  const lines = diff.split("\n");
  const shown = all ? lines : lines.slice(0, max);
  if (!diff.trim()) return <Empty>No diff available.</Empty>;
  return (
    <>
      <pre className="diffview">
        <code>
          {shown.map((l, i) => (
            <span key={i} className={`diff-line ${lineClass(l)}`}>
              {l || " "}
            </span>
          ))}
        </code>
      </pre>
      {lines.length > max ? (
        <button type="button" className="btn btn-text" onClick={() => setAll(!all)}>
          {all ? "Show less" : `Show all ${lines.length} lines`}
        </button>
      ) : null}
    </>
  );
}

/** The PR conversation: the agent's comments rendered, everyone else's as plain text. */
export function Conversation({
  comments,
  bot,
  highlight = [],
  prUrl,
  title = "Conversation",
}: {
  comments: Comment[];
  bot: string;
  highlight?: number[];
  prUrl?: string;
  title?: string;
}) {
  return (
    <Card
      title={title}
      aside={
        prUrl ? (
          <a className="btn btn-ghost" href={prUrl} target="_blank" rel="noreferrer">
            Open in forge ↗
          </a>
        ) : null
      }
    >
      {comments.length === 0 ? (
        <Empty>No comments on this PR yet.</Empty>
      ) : (
        <ol className="thread">
          {comments.map((c) => {
            const isBot = c.author === bot;
            return (
              <li key={c.id} className={`comment ${isBot ? "comment-bot" : "comment-human"}`}>
                <header>
                  <span className={`avatar ${isBot ? "avatar-bot" : ""}`} aria-hidden="true">
                    {isBot ? "b" : (c.author[0] ?? "?").toUpperCase()}
                  </span>
                  <strong>{isBot ? "Bugaboo agent" : c.author}</strong>
                  {isBot ? <Pill tone="info">agent</Pill> : <Pill>untrusted text</Pill>}
                  {highlight.includes(c.id) ? <Pill tone="good">from this run</Pill> : null}
                  <span className="muted">{ago(c.createdAt)}</span>
                </header>
                {isBot ? <Markdown text={c.body} /> : <pre className="human-text">{c.body}</pre>}
              </li>
            );
          })}
        </ol>
      )}
    </Card>
  );
}
