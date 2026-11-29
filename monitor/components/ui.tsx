import type { ReactNode } from "react";

import type { Tone } from "@/lib/format";

export function Pill({
  tone = "muted",
  children,
  title,
  testId,
}: {
  tone?: Tone;
  children: ReactNode;
  title?: string;
  testId?: string;
}) {
  return (
    <span className={`pill pill-${tone}`} title={title} data-testid={testId}>
      {children}
    </span>
  );
}

export function Card({
  title,
  aside,
  children,
  className = "",
}: {
  title?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {title || aside ? (
        <header className="card-head">
          {title ? <h3>{title}</h3> : <span />}
          {aside}
        </header>
      ) : null}
      {children}
    </section>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Dot({ tone }: { tone: Tone }) {
  return <span className={`dot dot-${tone}`} aria-hidden="true" />;
}

export function TestList({ ids, tone }: { ids: string[]; tone: Tone }) {
  return (
    <ul className="tests">
      {ids.map((id) => (
        <li key={id}>
          <Dot tone={tone} />
          <code>{id}</code>
        </li>
      ))}
    </ul>
  );
}
