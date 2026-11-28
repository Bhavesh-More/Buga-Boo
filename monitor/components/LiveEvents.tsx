"use client";

import { useEffect, useReducer, useState } from "react";

import {
  empty,
  formatUsd,
  isActive,
  type KillLevel,
  parseEvent,
  reduce,
  type RunCard,
  type State,
  type TraceEvent,
} from "@/lib/runs";

type Action = { type: "event"; event: TraceEvent };

function reducer(state: State, action: Action): State {
  return reduce(state, action.event);
}

async function kill(level: KillLevel, runId: string | null): Promise<string> {
  const res = await fetch("/api/kill", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ level, run_id: runId }),
  });
  const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) return `kill failed (${res.status})`;
  const scope = runId ?? "all runs";
  return `${String(body.level).toUpperCase()} engaged for ${scope} in ${String(body.latency_ms)} ms; ${String(body.cancelled_intents)} pending intent(s) cancelled`;
}

function KillButtons({ runId, onResult }: { runId: string | null; onResult: (m: string) => void }) {
  const press = (level: KillLevel) => async () => {
    if (level === "revoke" && !window.confirm("Revoke the forge token? Recovery needs bootstrap."))
      return;
    onResult(await kill(level, runId));
  };
  return (
    <span className="kill-buttons">
      <button type="button" onClick={press("pause")}>
        Pause
      </button>
      <button
        type="button"
        className="kill"
        onClick={press("stop")}
        data-testid={runId ? `kill-${runId}` : "kill-all"}
      >
        Kill
      </button>
      {runId === null && (
        <button type="button" onClick={press("revoke")}>
          Revoke token
        </button>
      )}
    </span>
  );
}

function Card({ card, onResult }: { card: RunCard; onResult: (m: string) => void }) {
  const active = isActive(card);
  return (
    <article className={`run ${active ? "active" : "done"}`} data-testid={`run-${card.runId}`}>
      <header>
        <code>{card.runId}</code> {card.pr ? <span>PR #{card.pr}</span> : null}{" "}
        <strong className={`outcome outcome-${card.outcome ?? "running"}`}>
          {card.outcome ?? (card.paused ? "PAUSED" : card.stage)}
        </strong>
        {card.replayed ? <span className="mode mode-replay">replayed model</span> : null}
        {active ? <KillButtons runId={card.runId} onResult={onResult} /> : null}
      </header>
      <p className="stages">
        {card.stagesDone.join(" → ")}
        {active && !card.stagesDone.includes(card.stage) ? ` → ${card.stage}…` : ""}
      </p>
      <p className="cost">
        {card.llmCalls} model call(s) · {card.tokens} tokens · {formatUsd(card.usd)}
      </p>
      {card.lanes.length > 0 && (
        <ol className="lanes">
          {card.lanes.map((l) => (
            <li key={l.attempt} className={l.passed ? "ok" : "bad"}>
              candidate {l.attempt}: {l.files.join(", ") || "no edit"} · {l.diffLines} lines ·{" "}
              {l.passed ? "failing tests pass" : "rejected"}
            </li>
          ))}
        </ol>
      )}
      {card.verdicts.length > 0 && (
        <ul className="verdicts">
          {card.verdicts.map((v, i) => (
            <li key={`${v.kind}-${i}`} className={v.verdict === "ALLOW" ? "ok" : "bad"}>
              {v.kind}: {v.verdict}
              {v.rules.length ? ` (${v.rules.join(", ")})` : ""}
            </li>
          ))}
        </ul>
      )}
      {card.killed && (
        <p className="killed">
          killed ({card.killed.level}) in {card.killed.latencyMs} ms · {card.killed.containers}{" "}
          container(s) stopped · {card.cancelledIntents} intent(s) cancelled
        </p>
      )}
      {card.refusal ? <p className="detail">reason: {card.refusal}</p> : null}
    </article>
  );
}

/** Live runs from the SSE stream: stage, candidate lanes, gateway verdicts, cost and Kill. */
export function LiveEvents() {
  const [state, dispatch] = useReducer(reducer, empty);
  const [connected, setConnected] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => {
    const source = new EventSource("/api/events");
    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false);
    source.addEventListener("trace", (msg: MessageEvent<string>) => {
      const event = parseEvent(msg.data);
      if (event) dispatch({ type: "event", event });
    });
    return () => source.close();
  }, []);

  const cards = state.order.map((id) => state.runs[id]).filter((c): c is RunCard => !!c);
  const usd = cards.reduce((sum, c) => sum + c.usd, 0);
  return (
    <section aria-label="Live runs">
      <h2>
        Runs <span className={connected ? "ok" : "bad"}>{connected ? "live" : "offline"}</span>{" "}
        <span className="cost">total {formatUsd(usd)}</span>{" "}
        <KillButtons runId={null} onResult={setMessage} />
      </h2>
      {message ? (
        <p role="status" className="kill-result">
          {message}
        </p>
      ) : null}
      {cards.length === 0 ? <p>No runs yet. Open or push to a PR.</p> : null}
      {cards.map((c) => (
        <Card key={c.runId} card={c} onResult={setMessage} />
      ))}
    </section>
  );
}
