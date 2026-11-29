"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import type { Comment, CommitStatus, PullCommit, PullDetail, PullFile } from "@/lib/forge";
import { parseRoute, type Route } from "@/lib/route";

/**
 * Polls `url` every `every` ms. A change of `bump` asks for an early refresh (debounced), but
 * never drops a fetch already in flight: under a burst of events (the SSE backlog on connect)
 * cancelling on every bump meant no response ever landed. The newest response wins.
 */
export function usePoll<T>(url: string | null, every: number, fallback: T, bump = 0): T {
  const [value, setValue] = useState<T>(fallback);
  const latest = useRef(0);
  const load = useCallback(async () => {
    if (!url) return;
    const ticket = ++latest.current;
    try {
      const res = await fetch(url, { cache: "no-store" });
      const body = (await res.json()) as T;
      if (ticket === latest.current) setValue(body);
    } catch {
      /* keep last value */
    }
  }, [url]);
  useEffect(() => {
    const first = setTimeout(() => void load(), 0);
    const timer = every > 0 ? setInterval(() => void load(), every) : undefined;
    return () => {
      clearTimeout(first);
      if (timer) clearInterval(timer);
    };
  }, [load, every]);
  useEffect(() => {
    if (bump === 0) return;
    const timer = setTimeout(() => void load(), 500);
    return () => clearTimeout(timer);
  }, [bump, load]);
  return value;
}

export type PullBundle = {
  available: boolean;
  bot: string;
  pull: PullDetail | null;
  files: PullFile[];
  commits: PullCommit[];
  statuses: CommitStatus[];
  diff: string;
  comments: Comment[];
};

const EMPTY_PULL: PullBundle = {
  available: false,
  bot: "",
  pull: null,
  files: [],
  commits: [],
  statuses: [],
  diff: "",
  comments: [],
};

/** One PR's full bundle; refreshed when `bump` changes (a new comment or outcome). */
export function usePull(repo: string | undefined, pr: number | undefined, bump = 0) {
  const url = repo && pr ? `/api/pulls/${pr}?repo=${encodeURIComponent(repo)}` : null;
  const data = usePoll<PullBundle & { key?: string }>(url, 20_000, EMPTY_PULL, bump);
  return data.pull && data.pull.number === pr ? data : { ...EMPTY_PULL, bot: data.bot };
}

function subscribe(cb: () => void): () => void {
  window.addEventListener("hashchange", cb);
  return () => window.removeEventListener("hashchange", cb);
}

/** The current hash route; navigate() changes it (history and refresh keep the place). */
export function useRoute(): [Route, (r: string) => void] {
  const hash = useSyncExternalStore(
    subscribe,
    () => window.location.hash,
    () => "",
  );
  const navigate = useCallback((to: string) => {
    if (window.location.hash !== to) window.location.hash = to;
  }, []);
  return [parseRoute(hash), navigate];
}
