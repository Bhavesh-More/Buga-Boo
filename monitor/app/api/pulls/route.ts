import { defaultRepo, giteaBase, parsePulls, REPO_RE } from "@/lib/forge";

export const dynamic = "force-dynamic";

/** The repo's pull requests, read anonymously from the forge (the monitor holds no token). */
export async function GET(req: Request): Promise<Response> {
  const repo = new URL(req.url).searchParams.get("repo") ?? defaultRepo();
  if (!REPO_RE.test(repo)) return Response.json({ error: "invalid repo" }, { status: 422 });
  try {
    const res = await fetch(`${giteaBase()}/api/v1/repos/${repo}/pulls?state=all&limit=50`, {
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) return Response.json({ available: false, repo, pulls: [] });
    return Response.json({ available: true, repo, pulls: parsePulls(await res.json()) });
  } catch {
    return Response.json({ available: false, repo, pulls: [] });
  }
}
