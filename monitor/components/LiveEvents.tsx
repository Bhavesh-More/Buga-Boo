"use client";

import { useEffect, useState } from "react";

type Line = { at: string; event: string; data: string };

/** C00: shows the raw SSE feed. TODO(C26): worker lanes, tool calls, verdicts, cost, Kill. */
export function LiveEvents() {
  const [lines, setLines] = useState<Line[]>([]);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    const source = new EventSource("/api/events");
    const push = (event: string) => (msg: MessageEvent<string>) =>
      setLines((prev) =>
        [{ at: new Date().toISOString(), event, data: msg.data }, ...prev].slice(0, 50),
      );
    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false);
    source.addEventListener("hello", push("hello"));
    source.addEventListener("heartbeat", push("heartbeat"));
    return () => source.close();
  }, []);

  return (
    <section aria-label="Live events">
      <h2>
        Event stream{" "}
        <span className={connected ? "ok" : "bad"}>{connected ? "connected" : "offline"}</span>
      </h2>
      <ol className="events">
        {lines.map((l) => (
          <li key={`${l.at}-${l.event}`}>
            <code>{l.at}</code> <strong>{l.event}</strong> <code>{l.data}</code>
          </li>
        ))}
      </ol>
    </section>
  );
}
