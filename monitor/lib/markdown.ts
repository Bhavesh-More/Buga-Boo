/**
 * A small Markdown subset parser for PR comments: headings, paragraphs, lists, quotes, fenced
 * code, tables and <details>. It returns plain data that components render as React elements,
 * so no comment text ever becomes HTML (comments can come from anyone who can reach the PR).
 */

export type Inline =
  | { t: "text"; v: string }
  | { t: "code"; v: string }
  | { t: "strong"; v: string }
  | { t: "em"; v: string };

export type Block =
  | { t: "heading"; level: number; inline: Inline[] }
  | { t: "para"; inline: Inline[] }
  | { t: "list"; ordered: boolean; items: Inline[][] }
  | { t: "quote"; inline: Inline[][] }
  | { t: "code"; lang: string; v: string }
  | { t: "table"; head: Inline[][]; rows: Inline[][][] }
  | { t: "details"; summary: string; blocks: Block[] };

const MAX_INPUT = 64_000;

export function parseInline(s: string): Inline[] {
  const out: Inline[] = [];
  const re = /`([^`]+)`|\*\*([^*]+)\*\*|(?<![\w*])\*([^*\s][^*]*)\*(?![\w*])/g;
  let last = 0;
  for (let m = re.exec(s); m !== null; m = re.exec(s)) {
    if (m.index > last) out.push({ t: "text", v: s.slice(last, m.index) });
    if (m[1] !== undefined) out.push({ t: "code", v: m[1] });
    else if (m[2] !== undefined) out.push({ t: "strong", v: m[2] });
    else if (m[3] !== undefined) out.push({ t: "em", v: m[3] });
    last = m.index + m[0].length;
  }
  if (last < s.length) out.push({ t: "text", v: s.slice(last) });
  return out;
}

function cells(line: string): string[] {
  const inner = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return inner.split("|").map((c) => c.trim());
}

const isTableSep = (l: string) => /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/.test(l);
const tag = (s: string) => s.replace(/<[^>]*>/g, "").trim();

function parseLines(lines: string[]): Block[] {
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const fence = /^\s*(`{3,})(\S*)\s*$/.exec(line);
    if (fence) {
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !(lines[i] ?? "").trim().startsWith(fence[1] ?? "```")) {
        body.push(lines[i] ?? "");
        i += 1;
      }
      i += 1;
      blocks.push({ t: "code", lang: fence[2] ?? "", v: body.join("\n") });
      continue;
    }
    if (/^\s*<details>/i.test(line)) {
      const summary = /<summary>(.*?)<\/summary>/i.exec(line)?.[1] ?? "";
      const body: string[] = [];
      let depth = 1;
      const rest = line.replace(/^\s*<details>/i, "").replace(/<summary>.*?<\/summary>/i, "");
      if (rest.trim()) body.push(rest);
      i += 1;
      let sum = summary;
      while (i < lines.length) {
        const l = lines[i] ?? "";
        if (/<details>/i.test(l)) depth += 1;
        if (/<\/details>/i.test(l)) {
          depth -= 1;
          if (depth === 0) {
            i += 1;
            break;
          }
        }
        if (!sum && /<summary>/i.test(l)) sum = /<summary>(.*?)<\/summary>/i.exec(l)?.[1] ?? "";
        else body.push(l);
        i += 1;
      }
      blocks.push({ t: "details", summary: tag(sum) || "Details", blocks: parseLines(body) });
      continue;
    }
    const h = /^(#{1,6})\s+(.*)$/.exec(line);
    if (h) {
      blocks.push({ t: "heading", level: (h[1] ?? "#").length, inline: parseInline(h[2] ?? "") });
      i += 1;
      continue;
    }
    if (line.includes("|") && isTableSep(lines[i + 1] ?? "")) {
      const head = cells(line).map(parseInline);
      const rows: Inline[][][] = [];
      i += 2;
      while (i < lines.length && (lines[i] ?? "").includes("|") && (lines[i] ?? "").trim()) {
        rows.push(cells(lines[i] ?? "").map(parseInline));
        i += 1;
      }
      blocks.push({ t: "table", head, rows });
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quote: Inline[][] = [];
      while (i < lines.length && /^\s*>/.test(lines[i] ?? "")) {
        quote.push(parseInline((lines[i] ?? "").replace(/^\s*>\s?/, "")));
        i += 1;
      }
      blocks.push({ t: "quote", inline: quote });
      continue;
    }
    const item = /^\s*([-*+]|\d+[.)])\s+(.*)$/;
    if (item.test(line)) {
      const ordered = /^\s*\d/.test(line);
      const items: Inline[][] = [];
      while (i < lines.length && item.test(lines[i] ?? "")) {
        items.push(parseInline(item.exec(lines[i] ?? "")?.[2] ?? ""));
        i += 1;
      }
      blocks.push({ t: "list", ordered, items });
      continue;
    }
    const para: string[] = [];
    while (
      i < lines.length &&
      (lines[i] ?? "").trim() &&
      !/^(#{1,6}\s|\s*```|\s*>|\s*<details>|\s*([-*+]|\d+[.)])\s)/i.test(lines[i] ?? "")
    ) {
      para.push((lines[i] ?? "").trim());
      i += 1;
    }
    if (para.length === 0) {
      para.push(line.trim());
      i += 1;
    }
    blocks.push({ t: "para", inline: parseInline(tag(para.join(" "))) });
  }
  return blocks;
}

export function parseMarkdown(text: string): Block[] {
  return parseLines(text.slice(0, MAX_INPUT).replace(/\r\n?/g, "\n").split("\n"));
}
