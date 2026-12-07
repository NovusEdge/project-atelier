import { describe, expect, it } from "vitest";
import { PLAN, RUN_SUMMARY, session } from "../testing/node-api";
import { parsePlanEdit, proposalOf, sessionPollMs } from "./state";

describe("how often a session is asked again", () => {
  it("is often while the lead works or a run is in progress, and now and then otherwise", () => {
    expect(sessionPollMs(session({ working: true }))).toBe(3000);
    expect(sessionPollMs(session({ runs: [RUN_SUMMARY] }))).toBe(3000);
    expect(sessionPollMs(session({ runs: [{ ...RUN_SUMMARY, status: "done" }] }))).toBe(30_000);
  });
});

describe("the owner's edit of a plan", () => {
  it("is stopped before it is sent when it is not one JSON object", () => {
    expect(parsePlanEdit('{"intent": "x"')).toEqual({
      problem: expect.stringMatching(/^The plan is not valid JSON: /),
    });
    expect(parsePlanEdit("[]")).toEqual({ problem: "The plan must be one JSON object." });
    expect(parsePlanEdit('{"intent": "x"}')).toEqual({ plan: { intent: "x" } });
  });

  it("keeps the plan's VMs and tracks, so approval approves the compute the lead proposed", () => {
    const edit = proposalOf({ ...PLAN, tracks: [{ ...PLAN.tracks[0], cpus: 2 }] });
    expect(edit.vms).toEqual(PLAN.vms);
    expect(edit.tracks[0].cpus).toBe(2);
  });
});
