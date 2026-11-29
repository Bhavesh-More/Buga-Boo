import { describe, expect, it } from "vitest";

import { href, parseRoute } from "@/lib/route";

describe("routes", () => {
  it("parses every view and its id", () => {
    expect(parseRoute("")).toEqual({ view: "overview" });
    expect(parseRoute("#/runs")).toEqual({ view: "runs" });
    expect(parseRoute("#/runs/run-20261129T065621-ebbfcf8d")).toEqual({
      view: "runs",
      id: "run-20261129T065621-ebbfcf8d",
    });
    expect(parseRoute("#/pulls/12")).toEqual({ view: "pulls", id: "12" });
    expect(parseRoute("#/logs/run-a")).toEqual({ view: "logs", id: "run-a" });
    expect(parseRoute("#/agent")).toEqual({ view: "agent" });
  });

  it("drops bad ids and unknown views", () => {
    expect(parseRoute("#/runs/../../etc")).toEqual({ view: "runs" });
    expect(parseRoute("#/pulls/abc")).toEqual({ view: "pulls" });
    expect(parseRoute("#/pulls/run-x")).toEqual({ view: "pulls" });
    expect(parseRoute("#/admin")).toEqual({ view: "overview" });
    expect(parseRoute("#/runs/<script>")).toEqual({ view: "runs" });
  });

  it("round-trips", () => {
    for (const r of [{ view: "pulls", id: "3" }, { view: "overview" }] as const)
      expect(parseRoute(href(r))).toEqual(r);
  });
});
