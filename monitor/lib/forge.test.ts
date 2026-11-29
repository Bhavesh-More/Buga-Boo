import { describe, expect, it } from "vitest";

import { parseComments, parsePulls, REPO_RE } from "@/lib/forge";
import { ago, branchLabel, duration, outcomeInfo } from "@/lib/format";

describe("parsePulls", () => {
  it("keeps the fields the monitor needs and drops the rest", () => {
    const [p] = parsePulls([
      {
        number: 18,
        title: "migrations: 2026 rates",
        state: "open",
        user: { login: "bb-admin", email: "secret@example.com" },
        head: { ref: "scenario/S8-x", sha: "eec1" },
        base: { ref: "main" },
        html_url: "http://localhost:3000/bb-admin/invoicekit/pulls/18",
        updated_at: "2026-11-29T09:35:27Z",
      },
    ]);
    expect(p).toEqual({
      number: 18,
      title: "migrations: 2026 rates",
      state: "open",
      author: "bb-admin",
      headRef: "scenario/S8-x",
      baseRef: "main",
      headSha: "eec1",
      url: "http://localhost:3000/bb-admin/invoicekit/pulls/18",
      updatedAt: "2026-11-29T09:35:27Z",
      merged: false,
    });
    expect(JSON.stringify(p)).not.toContain("secret@");
  });

  it("refuses non-http links and malformed entries", () => {
    const pulls = parsePulls([
      { number: 1, html_url: "javascript:alert(1)" },
      { title: "no number" },
      null,
      "x",
    ]);
    expect(pulls).toHaveLength(1);
    expect(pulls[0]?.url).toBe("");
    expect(parsePulls({ not: "a list" })).toEqual([]);
  });
});

describe("parseComments", () => {
  it("keeps author and body, caps huge bodies", () => {
    const [c] = parseComments([
      { id: 5, user: { login: "bugaboo-bot" }, body: "x".repeat(100_000), created_at: "t" },
    ]);
    expect(c?.author).toBe("bugaboo-bot");
    expect(c?.body).toHaveLength(64_000);
    expect(parseComments([{ body: "no id" }])).toEqual([]);
  });
});

describe("REPO_RE", () => {
  it("accepts owner/name and rejects path tricks", () => {
    expect(REPO_RE.test("bb-admin/invoicekit")).toBe(true);
    expect(REPO_RE.test("my.org/repo.js")).toBe(true);
    for (const bad of [
      "../etc",
      "a/..",
      "./b",
      ".hidden/x",
      "a/b/c",
      "a/b?x=1",
      "a",
      "a/b#",
      "a /b",
    ])
      expect(REPO_RE.test(bad)).toBe(false);
  });
});

describe("format", () => {
  it("labels outcomes and falls back for running runs", () => {
    expect(outcomeInfo("FIXED_PUSHED").tone).toBe("good");
    expect(outcomeInfo("REFUSED_POLICY").tone).toBe("bad");
    expect(outcomeInfo(undefined, "QUEUED").label).toBe("Queued");
    expect(outcomeInfo(undefined, "RUNNING").label).toBe("Running");
    expect(outcomeInfo("SOMETHING_NEW").label).toBe("Running");
  });

  it("turns scenario branches into readable labels", () => {
    expect(branchLabel("scenario/S18-subtle-rounding")).toBe("S18 · subtle rounding");
    expect(branchLabel("feature/x")).toBe("feature/x");
    expect(branchLabel(undefined)).toBe("");
  });

  it("formats relative times and durations", () => {
    const now = Date.parse("2026-11-29T10:00:00Z");
    expect(ago("2026-11-29T09:59:30Z", now)).toBe("30s ago");
    expect(ago("2026-11-29T09:00:00Z", now)).toBe("1h ago");
    expect(ago("garbage", now)).toBe("");
    expect(duration("2026-11-29T10:00:00Z", "2026-11-29T10:00:05.5Z")).toBe("5.5 s");
    expect(duration("2026-11-29T10:00:05Z", "2026-11-29T10:00:00Z")).toBe("");
  });
});
