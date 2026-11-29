import { describe, expect, it } from "vitest";

import { type Block, parseInline, parseMarkdown } from "@/lib/markdown";

const EVIDENCE = [
  "### Bugaboo fixed the failing tests",
  "",
  "Outcome: `FIXED_PUSHED`. pushed d737fb7a26ed: 1 failing test(s) fixed",
  "",
  "| Check | Result | Detail |",
  "| --- | --- | --- |",
  "| `CONTRACT_FAIL_TO_PASS` | pass | 1 failing test(s) now pass |",
  "| `CONTRACT_REVERT` | FAIL | passes without the fix |",
  "",
  "**Security**: Bugaboo ignored text that tried to steer it:",
  "",
  "- `instruction_override` in the pr body, line 1",
  "",
  "> **Skipped:** no refactor",
  "",
  "<details><summary>Diff</summary>",
  "",
  "```diff",
  "-    return x",
  "+    return x + 1",
  "```",
  "",
  "</details>",
  "",
  "Evidence: trace `abc` · sandbox `sha256:1`",
].join("\n");

describe("parseMarkdown", () => {
  it("parses the evidence comment's structure", () => {
    const kinds = parseMarkdown(EVIDENCE).map((b) => b.t);
    expect(kinds).toEqual(["heading", "para", "table", "para", "list", "quote", "details", "para"]);
  });

  it("parses tables into head and rows of cells", () => {
    const table = parseMarkdown(EVIDENCE).find((b) => b.t === "table") as Extract<
      Block,
      { t: "table" }
    >;
    expect(table.head).toHaveLength(3);
    expect(table.rows).toHaveLength(2);
    expect(table.rows[1]?.[1]).toEqual([{ t: "text", v: "FAIL" }]);
    expect(table.rows[0]?.[0]).toEqual([{ t: "code", v: "CONTRACT_FAIL_TO_PASS" }]);
  });

  it("keeps the diff inside details as a fenced diff block", () => {
    const details = parseMarkdown(EVIDENCE).find((b) => b.t === "details") as Extract<
      Block,
      { t: "details" }
    >;
    expect(details.summary).toBe("Diff");
    expect(details.blocks).toEqual([
      { t: "code", lang: "diff", v: "-    return x\n+    return x + 1" },
    ]);
  });

  it("never produces HTML: tags in text become plain text without the tag", () => {
    const blocks = parseMarkdown('<img src=x onerror="alert(1)"> hi <script>bad()</script>');
    const json = JSON.stringify(blocks);
    expect(json).not.toContain("<img");
    expect(json).not.toContain("<script");
    expect(blocks[0]?.t).toBe("para");
  });

  it("keeps an unterminated fence and details from swallowing errors", () => {
    expect(parseMarkdown("```\nopen fence")).toEqual([{ t: "code", lang: "", v: "open fence" }]);
    const d = parseMarkdown("<details><summary>S</summary>\ntext");
    expect(d[0]?.t).toBe("details");
  });

  it("handles CRLF, ordered lists and huge input", () => {
    const b = parseMarkdown("1. one\r\n2. two");
    expect(b).toEqual([
      {
        t: "list",
        ordered: true,
        items: [[{ t: "text", v: "one" }], [{ t: "text", v: "two" }]],
      },
    ]);
    expect(() => parseMarkdown("x".repeat(500_000))).not.toThrow();
  });
});

describe("parseInline", () => {
  it("splits code, bold and italics", () => {
    expect(parseInline("a `b` **c** *d* e")).toEqual([
      { t: "text", v: "a " },
      { t: "code", v: "b" },
      { t: "text", v: " " },
      { t: "strong", v: "c" },
      { t: "text", v: " " },
      { t: "em", v: "d" },
      { t: "text", v: " e" },
    ]);
  });

  it("does not treat a multiplication as emphasis", () => {
    expect(parseInline("2*3*4")).toEqual([{ t: "text", v: "2*3*4" }]);
  });
});
