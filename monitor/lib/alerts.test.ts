import { describe, expect, it } from "vitest";

import { parseAlerts } from "./alerts";

describe("parseAlerts", () => {
  it("keeps well-formed alerts of known kinds only", () => {
    const ok = { kind: "write_after_kill", run_id: "run-a", seq: 3, detail: "x" };
    expect(parseAlerts([ok, { ...ok, kind: "made_up" }, { ...ok, seq: "3" }, null, 7])).toEqual([
      ok,
    ]);
    expect(parseAlerts({ alerts: [ok] })).toEqual([]);
  });
});
