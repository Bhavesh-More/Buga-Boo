import {
  botLogin,
  defaultRepo,
  giteaBase,
  MAX_DIFF,
  parseComments,
  parseCommits,
  parseFiles,
  parsePullDetail,
  parseStatuses,
  REPO_RE,
} from "@/lib/forge";

export const dynamic = "force-dynamic";

async function get(url: string, text = false): Promise<unknown> {
  try {
    const res = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(5000) });
    if (!res.ok) return null;
    return text ? (await res.text()).slice(0, MAX_DIFF) : await res.json();
  } catch {
    return null;
  }
}

/**
 * Everything the monitor shows about one PR, read anonymously and read-only from the forge:
 * the PR (with its body), files, commits, head statuses, the diff and the conversation.
 * The body, diff and comments are untrusted text; the browser renders them as text only.
 */
export async function GET(
  req: Request,
  { params }: { params: Promise<{ n: string }> },
): Promise<Response> {
  const { n } = await params;
  const repo = new URL(req.url).searchParams.get("repo") ?? defaultRepo();
  if (!/^\d{1,9}$/.test(n) || !REPO_RE.test(repo))
    return Response.json({ error: "invalid request" }, { status: 422 });
  const api = `${giteaBase()}/api/v1/repos/${repo}`;
  const [pullRaw, files, commits, comments, diff] = await Promise.all([
    get(`${api}/pulls/${n}`),
    get(`${api}/pulls/${n}/files?limit=300`),
    get(`${api}/pulls/${n}/commits?limit=100`),
    get(`${api}/issues/${n}/comments`),
    get(`${api}/pulls/${n}.diff`, true),
  ]);
  const pull = parsePullDetail(pullRaw);
  const statuses =
    pull && /^[0-9a-f]{7,64}$/.test(pull.headSha)
      ? parseStatuses(await get(`${api}/commits/${pull.headSha}/status`))
      : [];
  return Response.json({
    available: pullRaw !== null,
    bot: botLogin(),
    pull,
    files: parseFiles(files),
    commits: parseCommits(commits),
    statuses,
    diff: typeof diff === "string" ? diff : "",
    comments: parseComments(comments),
  });
}
