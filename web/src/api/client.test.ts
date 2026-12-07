import { afterEach, describe, expect, it, vi } from "vitest";
import { EVENTS, PLAN, serveNode } from "../testing/node-api";
import {
  approve,
  createProject,
  createSession,
  deleteProject,
  deleteSession,
  draftTestRun,
  editPlan,
  eventsAfter,
  getProject,
  getRun,
  getSession,
  listModels,
  listProjects,
  say,
  updateProject,
  updateSession,
} from "./client";

afterEach(() => vi.unstubAllGlobals());

const NO_CONTENT = () => new Response(null, { status: 204 });
const { intent, hypotheses, experiments, pass_rules, kind, vms, tracks } = PLAN;
const PROPOSAL = { intent, hypotheses, experiments, pass_rules, kind, vms, tracks };

describe("the node client", () => {
  it.each([
    ["GET", "/api/projects?archived=true", undefined, () => listProjects(true)],
    ["GET", "/api/projects/a1", undefined, () => getProject("a1")],
    ["POST", "/api/projects", { name: "Example" }, () => createProject("Example")],
    [
      "PATCH",
      "/api/projects/a1",
      { name: "Renamed" },
      () => updateProject("a1", { name: "Renamed" }),
    ],
    ["DELETE", "/api/projects/a1", undefined, () => deleteProject("a1")],
    ["GET", "/api/models", undefined, () => listModels()],
    [
      "POST",
      "/api/projects/a1/sessions",
      { model: "verda:example-fast", title: "" },
      () => createSession("a1", "verda:example-fast"),
    ],
    ["GET", "/api/sessions/b1", undefined, () => getSession("b1")],
    [
      "PATCH",
      "/api/sessions/b1",
      { archived: true },
      () => updateSession("b1", { archived: true }),
    ],
    ["DELETE", "/api/sessions/b1", undefined, () => deleteSession("b1")],
    ["POST", "/api/sessions/b1/messages", { text: "Hello" }, () => say("b1", "Hello")],
    ["PUT", "/api/sessions/b1/plan", PROPOSAL, () => editPlan("b1", PROPOSAL)],
    ["POST", "/api/sessions/b1/approve", { version: 2 }, () => approve("b1", 2)],
    ["GET", "/api/runs/c1", undefined, () => getRun("c1")],
    ["POST", "/api/runs/c1/test", undefined, () => draftTestRun("c1")],
  ])("sends %s %s", async (method, url, body, call) => {
    const asked = serveNode({ [`${method} ${url}`]: method === "DELETE" ? NO_CONTENT() : {} });
    await call();
    expect(asked).toEqual([{ method, url, body }]);
  });

  it("gives the API's reason for a refusal, and a validation error by field", async () => {
    serveNode({
      "POST /api/sessions/b1/approve": Response.json(
        { detail: "plan version 3 is the one waiting, not 2" },
        { status: 409 },
      ),
      "PUT /api/sessions/b1/plan": Response.json(
        {
          detail: [
            {
              loc: ["body", "experiments", 0, "est_gpu_minutes"],
              msg: "Input should be less than or equal to 20",
              type: "less_than_equal",
            },
          ],
        },
        { status: 422 },
      ),
    });
    const stale = await approve("b1", 2).catch((error) => error);
    expect([stale.message, stale.status]).toEqual([
      "plan version 3 is the one waiting, not 2.",
      409,
    ]);
    const invalid = await editPlan("b1", PROPOSAL).catch((error) => error);
    expect(invalid.message).toBe(
      "experiments.0.est_gpu_minutes: Input should be less than or equal to 20.",
    );
  });

  it("reads a run's events a page at a time after the last one it holds", async () => {
    const page = (first: number, count: number) =>
      Array.from({ length: count }, (_, i) => ({ ...EVENTS[0], seq: first + i }));
    const asked = serveNode({
      "GET /api/runs/c1/events?after=7": page(8, 500),
      "GET /api/runs/c1/events?after=507": page(508, 2),
    });
    const events = await eventsAfter("c1", 7);
    expect(events.map((event) => event.seq)).toEqual(Array.from({ length: 502 }, (_, i) => 8 + i));
    expect(asked.map((request) => request.url)).toEqual([
      "/api/runs/c1/events?after=7",
      "/api/runs/c1/events?after=507",
    ]);
  });
});
