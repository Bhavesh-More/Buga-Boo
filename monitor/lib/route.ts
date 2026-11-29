/** Hash routes for the dashboard: #/overview, #/runs, #/runs/<run-id>, #/pulls/<n>, … Pure. */

export const VIEWS = ["overview", "runs", "pulls", "logs", "agent"] as const;
export type View = (typeof VIEWS)[number];
export type Route = { view: View; id?: string };

const RUN_ID = /^run-[A-Za-z0-9-]{1,80}$/;

export function parseRoute(hash: string): Route {
  const [view, id] = hash.replace(/^#\/?/, "").split("/");
  if (!VIEWS.includes(view as View)) return { view: "overview" };
  const v = view as View;
  if (v === "runs" && id && RUN_ID.test(id)) return { view: v, id };
  if (v === "pulls" && id && /^\d{1,9}$/.test(id)) return { view: v, id };
  if (v === "logs" && id && RUN_ID.test(id)) return { view: v, id };
  return { view: v };
}

export function href(route: Route): string {
  return `#/${route.view}${route.id ? `/${route.id}` : ""}`;
}
