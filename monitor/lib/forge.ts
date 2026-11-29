/**
 * Read-only view of the forge (Gitea) for the monitor: pull requests and their comments.
 * The monitor holds no forge token; the demo repo is public and read anonymously, like the
 * worker reads it. Every field is validated before it reaches the browser.
 */

export type Pull = {
  number: number;
  title: string;
  state: string;
  author: string;
  headRef: string;
  baseRef: string;
  headSha: string;
  url: string;
  updatedAt: string;
  merged: boolean;
};

export type Comment = {
  id: number;
  author: string;
  body: string;
  createdAt: string;
  updatedAt: string;
  url: string;
};

// owner/name; no segment may start with a dot, so "../x" cannot walk to another API path.
export const REPO_RE = /^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}\/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}$/;

export function giteaBase(): string {
  return process.env.BB_GITEA_INTERNAL_URL ?? "http://localhost:3000";
}

export function defaultRepo(): string {
  const owner = process.env.GITEA_REPO_OWNER ?? "bb-admin";
  const name = process.env.GITEA_REPO_NAME ?? "invoicekit";
  return `${owner}/${name}`;
}

export function botLogin(): string {
  return process.env.GITEA_BOT_USER ?? "bugaboo-bot";
}

const str = (v: unknown): string => (typeof v === "string" ? v : "");
const obj = (v: unknown): Record<string, unknown> =>
  typeof v === "object" && v !== null ? (v as Record<string, unknown>) : {};
const safeUrl = (v: unknown): string => {
  const s = str(v);
  return /^https?:\/\//.test(s) ? s : "";
};

export function parsePulls(value: unknown): Pull[] {
  if (!Array.isArray(value)) return [];
  return value
    .map(obj)
    .filter((p) => typeof p.number === "number")
    .map((p) => ({
      number: p.number as number,
      title: str(p.title).slice(0, 300),
      state: str(p.state),
      author: str(obj(p.user).login),
      headRef: str(obj(p.head).ref),
      baseRef: str(obj(p.base).ref),
      headSha: str(obj(p.head).sha),
      url: safeUrl(p.html_url),
      updatedAt: str(p.updated_at),
      merged: p.merged === true,
    }));
}

export type PullDetail = Pull & {
  body: string;
  additions: number;
  deletions: number;
  changedFiles: number;
  mergeable: boolean | null;
  createdAt: string;
  labels: string[];
};
export type PullFile = { filename: string; status: string; additions: number; deletions: number };
export type PullCommit = { sha: string; subject: string; author: string; date: string };
export type CommitStatus = { context: string; state: string; description: string };

const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
export const MAX_DIFF = 200_000;

export function parsePullDetail(value: unknown): PullDetail | null {
  const [base] = parsePulls([value]);
  if (!base) return null;
  const p = obj(value);
  return {
    ...base,
    body: str(p.body).slice(0, 20_000),
    additions: num(p.additions),
    deletions: num(p.deletions),
    changedFiles: num(p.changed_files),
    mergeable: typeof p.mergeable === "boolean" ? p.mergeable : null,
    createdAt: str(p.created_at),
    labels: Array.isArray(p.labels) ? p.labels.map((l) => str(obj(l).name)).filter(Boolean) : [],
  };
}

export function parseFiles(value: unknown): PullFile[] {
  if (!Array.isArray(value)) return [];
  return value
    .map(obj)
    .filter((f) => typeof f.filename === "string")
    .slice(0, 300)
    .map((f) => ({
      filename: str(f.filename),
      status: str(f.status),
      additions: num(f.additions),
      deletions: num(f.deletions),
    }));
}

export function parseCommits(value: unknown): PullCommit[] {
  if (!Array.isArray(value)) return [];
  return value
    .map(obj)
    .filter((c) => typeof c.sha === "string")
    .slice(0, 100)
    .map((c) => {
      const commit = obj(c.commit);
      const author = obj(commit.author);
      return {
        sha: str(c.sha),
        subject: (str(commit.message).split("\n")[0] ?? "").slice(0, 200),
        author: str(author.name) || str(obj(c.author).login),
        date: str(author.date),
      };
    });
}

export function parseStatuses(value: unknown): CommitStatus[] {
  const list = obj(value).statuses;
  if (!Array.isArray(list)) return [];
  return list
    .map(obj)
    .map((s) => ({
      context: str(s.context).slice(0, 100),
      state: str(s.status) || str(s.state),
      description: str(s.description).slice(0, 255),
    }))
    .filter((s) => s.context);
}

export function parseComments(value: unknown): Comment[] {
  if (!Array.isArray(value)) return [];
  return value
    .map(obj)
    .filter((c) => typeof c.id === "number")
    .map((c) => ({
      id: c.id as number,
      author: str(obj(c.user).login),
      body: str(c.body).slice(0, 64_000),
      createdAt: str(c.created_at),
      updatedAt: str(c.updated_at),
      url: safeUrl(c.html_url),
    }));
}
