import type { ReactNode } from "react";

import { type Block, type Inline, parseMarkdown } from "@/lib/markdown";

function inline(parts: Inline[]): ReactNode[] {
  return parts.map((p, i) => {
    if (p.t === "code") return <code key={i}>{p.v}</code>;
    if (p.t === "strong") return <strong key={i}>{p.v}</strong>;
    if (p.t === "em") return <em key={i}>{p.v}</em>;
    return <span key={i}>{p.v}</span>;
  });
}

function DiffLine({ line }: { line: string }) {
  const cls =
    line.startsWith("+") && !line.startsWith("+++")
      ? "add"
      : line.startsWith("-") && !line.startsWith("---")
        ? "del"
        : line.startsWith("@@")
          ? "hunk"
          : "";
  return <span className={`diff-line ${cls}`}>{line || " "}</span>;
}

function block(b: Block, key: number): ReactNode {
  switch (b.t) {
    case "heading": {
      const Tag = b.level <= 2 ? "h4" : "h5";
      return <Tag key={key}>{inline(b.inline)}</Tag>;
    }
    case "para":
      return <p key={key}>{inline(b.inline)}</p>;
    case "list": {
      const Tag = b.ordered ? "ol" : "ul";
      return (
        <Tag key={key}>
          {b.items.map((it, i) => (
            <li key={i}>{inline(it)}</li>
          ))}
        </Tag>
      );
    }
    case "quote":
      return (
        <blockquote key={key}>
          {b.inline.map((l, i) => (
            <p key={i}>{inline(l)}</p>
          ))}
        </blockquote>
      );
    case "code":
      return (
        <pre key={key} className={b.lang === "diff" ? "diff" : undefined}>
          <code>
            {b.lang === "diff" ? b.v.split("\n").map((l, i) => <DiffLine key={i} line={l} />) : b.v}
          </code>
        </pre>
      );
    case "table":
      return (
        <div key={key} className="table-wrap">
          <table>
            <thead>
              <tr>
                {b.head.map((h, i) => (
                  <th key={i}>{inline(h)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {b.rows.map((r, i) => (
                <tr key={i}>
                  {r.map((c, j) => (
                    <td key={j} className={/^(pass|FAIL)$/.test(cellText(c)) ? cellText(c) : ""}>
                      {inline(c)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "details":
      return (
        <details key={key}>
          <summary>{b.summary}</summary>
          {b.blocks.map(block)}
        </details>
      );
  }
}

const cellText = (c: Inline[]) => c.map((p) => p.v).join("");

/** Renders a comment's Markdown subset as React elements; never as raw HTML. */
export function Markdown({ text }: { text: string }) {
  return <div className="md">{parseMarkdown(text).map(block)}</div>;
}
