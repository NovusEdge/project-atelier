import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { projectsQuery, type SessionOut } from "../api/client";
import { routeTree } from "../routeTree.gen";
import { Conversation } from "../session/conversation";
import { PollError } from "../session/manage";
import { Approve, PlanEditor } from "../session/plan";
import {
  AT,
  COMPUTE,
  COORDINATION,
  EVENTS,
  FINDINGS,
  MODELS,
  PLAN_VERSION,
  PROJECT,
  PROJECT_SUMMARY,
  RUN_ID,
  RUN_SUMMARY,
  run,
  serveNode,
  session,
} from "../testing/node-api";

async function visit(path: string, prime?: (queryClient: QueryClient) => void): Promise<string> {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  prime?.(queryClient);
  const router = createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  await router.load();
  return renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

/** Visits a session's page, with the node answering for the session and anything else given. */
function visitSession(s: SessionOut, more: Record<string, unknown> = {}): Promise<string> {
  serveNode({ [`GET /api/sessions/${s.id}`]: s, ...more });
  return visit(`/sessions/${s.id}`);
}

/** The positions of `texts` in `html`, which must all be there, in that order. */
function inOrder(html: string, texts: string[]): boolean {
  const at = texts.map((text) => html.indexOf(text));
  return at.every((i, n) => i >= 0 && (n === 0 || i > at[n - 1]));
}

afterEach(() => vi.unstubAllGlobals());

describe("the projects page", () => {
  it("links every project, and lists the archived ones apart", async () => {
    const archived = {
      ...PROJECT_SUMMARY,
      id: "0000000000a2",
      name: "Example old",
      archived: true,
    };
    serveNode({
      "GET /api/projects?archived=false": [PROJECT_SUMMARY],
      "GET /api/projects?archived=true": [archived],
    });
    const html = await visit("/projects");
    expect(html).toContain(`href="/projects/${PROJECT_SUMMARY.id}"`);
    expect(inOrder(html, [">Archived<", "Example old", ">Unarchive<"])).toBe(true);
  });

  it("says so when no node answers at /api", async () => {
    vi.stubGlobal(
      "fetch",
      async () => new Response("<!doctype html>", { headers: { "content-type": "text/html" } }),
    );
    expect(await visit("/projects")).toContain("No node answers at /api on this site.");
  });
});

describe("the nav", () => {
  const NAV_LINK = 'href="/projects"';

  it("links Projects only once a node has answered", async () => {
    serveNode({});
    expect(await visit("/nodes")).not.toContain(NAV_LINK);
    const withNode = await visit("/nodes", (client) =>
      client.setQueryData(projectsQuery(false).queryKey, []),
    );
    expect(withNode).toContain(NAV_LINK);
  });

  it("keeps the wordmark whole whatever the links hold", async () => {
    serveNode({});
    expect(await visit("/nodes")).toMatch(/class="wordmark[^"]*whitespace-nowrap/);
  });

  it("reads the registry's bare 404 as no node", async () => {
    serveNode({
      "GET /api/projects?archived=false": Response.json({ detail: "not found" }, { status: 404 }),
    });
    expect(await visit("/projects")).toContain("No node answers at /api on this site.");
  });
});

describe("the project page", () => {
  it("shows its sessions, its runs and its reading list, and offers every model", async () => {
    serveNode({ [`GET /api/projects/${PROJECT.id}`]: PROJECT, "GET /api/models": MODELS });
    const html = await visit(`/projects/${PROJECT.id}`);
    expect(html).toContain(`href="/sessions/${PROJECT.sessions[0].id}"`);
    expect(html).toContain(`href="/sessions/${RUN_SUMMARY.session_id}#run-${RUN_ID}"`);
    expect(html).toContain(PROJECT.sources[0].title);
    for (const model of MODELS) expect(html).toContain(`value="${model.id}"`);
  });

  it("says why no session can start when no model is offered", async () => {
    serveNode({ [`GET /api/projects/${PROJECT.id}`]: PROJECT, "GET /api/models": [] });
    const html = await visit(`/projects/${PROJECT.id}`);
    expect(html).toContain("No model is offered");
    expect(html).not.toContain('name="question"');
  });
});

describe("the session page", () => {
  it("takes no message and no approval in an archived session", async () => {
    const html = await visitSession(session({ archived: true }));
    expect(html).toContain("This session is archived.");
    expect(html).not.toContain('data-section="message"');
    expect(html).not.toContain("Approve version");
  });

  it("shows that the lead is working, and what waits for its next turn below that", async () => {
    const s = session({
      working: true,
      conversation: [
        ...session().conversation,
        { kind: "owner", text: "Use three seeds.", turn: 2 },
        { kind: "owner", text: "Also try a lighter cart.", turn: null },
      ],
    });
    const html = await visitSession(s);
    const order = [
      "Use three seeds.",
      "The lead is working",
      "Waiting for the lead",
      "lighter cart",
    ];
    expect(inOrder(html, order)).toBe(true);
    expect(html).toContain("The lead reads this when its current turn ends.");
  });

  it("offers the waiting version for approval, with its rules and GPU estimates", async () => {
    const html = await visitSession(session());
    expect(html).toContain("Plan version 2 · by the owner · proposed");
    expect(html).toContain("Approve version 2");
    expect(html).toContain(
      "3 seeds · supported at a mean gain of 1.5 or more, every seed improving; refuted at 0.25 or less",
    );
    expect(html).toContain("about 2 GPU min");
    // The editor holds what PUT /plan takes, and not the limits the API derives.
    expect(html).toContain("&quot;intent&quot;");
    expect(html).not.toContain("&quot;limits&quot;");
  });

  it("keeps the owner's edit when a newer version arrives, and says so", () => {
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <PlanEditor
          sessionId={session().id}
          plan={{ ...PLAN_VERSION, version: 3, author: "lead" }}
          draft={{ base: 2, text: '{"intent": "my edit"}' }}
          setDraft={() => {}}
        />
      </QueryClientProvider>,
    );
    expect(html).toContain("Version 3 arrived while you edited version 2.");
    expect(html).toContain("my edit");
  });

  it("shows what waits for the owner with the lead's reason, and the latest posts", async () => {
    const approved = { ...PLAN_VERSION, status: "approved" as const, run_id: RUN_ID };
    const html = await visitSession(session({ plan: approved, runs: [RUN_SUMMARY] }), {
      [`GET /api/runs/${RUN_ID}`]: run({ ...COMPUTE, ...COORDINATION }),
      [`GET /api/runs/${RUN_ID}/events?after=0`]: EVENTS,
    });
    const requests = html.slice(html.indexOf('data-section="run-requests"'));
    expect(
      inOrder(requests, [
        "R1: 30 more web calls",
        "waiting",
        "Reason: T1 reads long papers.",
        ">Approve<",
        ">Refuse<",
      ]),
    ).toBe(true);
    expect(html).toContain('data-section="run-board"');
    expect(html).toContain("B1 · T2 · proposal, accepted");
  });

  it("shows a dataset post's name and keeps the newlines of a post", async () => {
    const approved = { ...PLAN_VERSION, status: "approved" as const, run_id: RUN_ID };
    const [post] = COORDINATION.board;
    const html = await visitSession(session({ plan: approved, runs: [RUN_SUMMARY] }), {
      [`GET /api/runs/${RUN_ID}`]: run({
        ...COMPUTE,
        board: [{ ...post, kind: "dataset", answer: null, name: "cart-pushes", text: "a\nb" }],
      }),
      [`GET /api/runs/${RUN_ID}/events?after=0`]: EVENTS,
    });
    expect(html).toContain("B1 · T2 · dataset cart-pushes");
    expect(html).toContain("whitespace-pre-wrap");
  });

  it("shows an expired request with no buttons", async () => {
    const approved = { ...PLAN_VERSION, status: "approved" as const, run_id: RUN_ID };
    const [waiting] = COORDINATION.requests;
    const html = await visitSession(session({ plan: approved, runs: [RUN_SUMMARY] }), {
      [`GET /api/runs/${RUN_ID}`]: run({
        ...COMPUTE,
        requests: [{ ...waiting, status: "expired" }],
      }),
      [`GET /api/runs/${RUN_ID}/events?after=0`]: EVENTS,
    });
    const requests = html.slice(html.indexOf('data-section="run-requests"'));
    expect(requests).toContain("expired");
    expect(requests).not.toContain("Approve R1");
    expect(requests).not.toContain("Refuse R1");
  });

  it("shows a run's VMs and tracks, and the lead's reason for each change", async () => {
    const approved = { ...PLAN_VERSION, status: "approved" as const, run_id: RUN_ID };
    const html = await visitSession(session({ plan: approved, runs: [RUN_SUMMARY] }), {
      [`GET /api/runs/${RUN_ID}`]: run(COMPUTE),
      [`GET /api/runs/${RUN_ID}/events?after=0`]: EVENTS,
    });
    expect(html).toContain('data-section="run-compute"');
    const start = html.indexOf('data-section="run-compute"');
    const compute = html.slice(start, html.indexOf('data-section="run-experiments"'));
    expect(inOrder(compute, ["V1", "default VM", "open"])).toBe(true);
    expect(
      inOrder(compute, [
        "T1",
        "Balance the heavy cart",
        "on V1 · 3 CPUs, 6 GB, 0 GPU shares",
        "running",
      ]),
    ).toBe(true);
    expect(html).toContain("start_agent T1: The VM is up.");
    expect(html).toContain("set_gpu_shares T1 to 2: Give it more.");
    expect(html).toContain("finish_run: Done.");
  });

  it("shows a run in progress: its experiments' metrics and its latest events", async () => {
    const approved = { ...PLAN_VERSION, status: "approved" as const, run_id: RUN_ID };
    const html = await visitSession(session({ plan: approved, runs: [RUN_SUMMARY] }), {
      [`GET /api/runs/${RUN_ID}`]: run(),
      [`GET /api/runs/${RUN_ID}/events?after=0`]: EVENTS,
    });
    expect(html).toContain(`id="run-${RUN_ID}"`);
    expect(inOrder(html, ["seconds_balanced_seed1", ">8.5<"])).toBe(true);
    expect(html).toContain(EVENTS[1].message);
  });

  it("shows a finished run's verdicts, with each metric token as its recorded value", async () => {
    const done = run({ status: "done", ended_at: AT, findings: FINDINGS });
    const html = await visitSession(session({ runs: [{ ...RUN_SUMMARY, status: "done" }] }), {
      [`GET /api/runs/${RUN_ID}`]: done,
      [`GET /api/runs/${RUN_ID}/events?after=0`]: EVENTS,
    });
    expect(html).toContain("computed from the pass rules");
    expect(html).toContain(">9.75</a> seconds.");
    expect(html).not.toContain("[E1:seconds_balanced]");
  });

  it("shows the lead's metric tokens as the values its runs recorded", async () => {
    const done = run({ status: "done", ended_at: AT, findings: FINDINGS });
    const lead = { kind: "lead" as const, text: "It held [E1:seconds_balanced] longer.", turn: 2 };
    const s = session({
      runs: [{ ...RUN_SUMMARY, status: "done" }],
      conversation: [...session().conversation, lead],
    });
    const html = await visitSession(s, {
      [`GET /api/runs/${RUN_ID}`]: done,
      [`GET /api/runs/${RUN_ID}/events?after=0`]: EVENTS,
    });
    expect(html).toContain(">9.75</a> longer.");
  });

  it("tells the owner what to do after a failed turn", async () => {
    const note = { kind: "note" as const, text: "The turn failed: example reason.", turn: 2 };
    const html = await visitSession(session({ conversation: [note] }));
    expect(html).toContain("Send another message to try again");
  });

  it("does not call the lead busy after a poll failed, and says the poll failed", () => {
    const working = session({ working: true });
    const shown = (stale: boolean) =>
      renderToStaticMarkup(
        <QueryClientProvider client={new QueryClient()}>
          <Conversation session={working} known={new Map()} stale={stale} />
          <PollError error={stale ? new Error("The node's API answered HTTP 502.") : null} />
        </QueryClientProvider>,
      );
    expect(shown(false)).toContain("The lead is working");
    expect(shown(true)).not.toContain("The lead is working");
    expect(shown(true)).toContain(
      "could not ask the node again: The node&#x27;s API answered HTTP 502.",
    );
  });

  it("holds approval back while an edit is unsaved", () => {
    const approve = (hasDraft: boolean) =>
      renderToStaticMarkup(
        <QueryClientProvider client={new QueryClient()}>
          <Approve sessionId="b1" version={2} hasDraft={hasDraft} />
        </QueryClientProvider>,
      );
    expect(approve(false)).not.toContain("disabled");
    expect(approve(true)).toContain("disabled");
    expect(approve(true)).toContain("Save it as a new version or discard it first");
  });
});
