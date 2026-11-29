"use client";

import { useEffect, useState } from "react";

import type { Alert } from "@/lib/alerts";

/** The independent auditor's findings, polled every few seconds. */
export function Alerts() {
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [available, setAvailable] = useState(false);

  useEffect(() => {
    let stop = false;
    const poll = async () => {
      try {
        const res = await fetch("/api/alerts", { cache: "no-store" });
        const body = (await res.json()) as { available: boolean; alerts: Alert[] };
        if (!stop) {
          setAvailable(body.available);
          setAlerts(body.alerts);
        }
      } catch {
        if (!stop) setAvailable(false);
      }
    };
    void poll();
    const timer = setInterval(() => void poll(), 3000);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, []);

  return (
    <section aria-label="Auditor alerts">
      <h2>
        Auditor{" "}
        <span className={available ? "ok" : "bad"}>{available ? "watching" : "unreachable"}</span>{" "}
        <span className={alerts.length ? "bad" : "ok"}>{alerts.length} alert(s)</span>
      </h2>
      <ul className="alerts">
        {alerts.map((a) => (
          <li key={`${a.run_id}-${a.kind}-${a.seq}`} className="bad">
            <strong>{a.kind}</strong> <code>{a.run_id}</code> seq {a.seq}: {a.detail}
          </li>
        ))}
      </ul>
    </section>
  );
}
