import { describe, expect, it } from "vitest";

import { modeLabel, parseHealth } from "./status";

describe("modeLabel", () => {
  it("labels replay and live mode", () => {
    expect(modeLabel("replay")).toBe("replay mode");
    expect(modeLabel("live")).toBe("live mode");
    expect(modeLabel(undefined)).toBe("unknown mode");
  });
});

describe("parseHealth", () => {
  it("accepts a full health body and rejects partial ones", () => {
    const ok = {
      status: "ok",
      mode: "replay",
      version: "0.1.0",
      redis: "ok",
      forge_token: "missing",
    };
    expect(parseHealth(ok)).toEqual(ok);
    expect(parseHealth({ status: "ok" })).toBeNull();
    expect(parseHealth(null)).toBeNull();
  });
});
