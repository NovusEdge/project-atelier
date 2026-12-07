import { type QueryClient, queryOptions } from "@tanstack/react-query";
import { refusal } from "../net/node";
import { isLive, LIVE_MS, sessionPollMs } from "../session/state";
import type {
  Event,
  ModelChoice,
  PlanProposal,
  ProjectOut,
  ProjectPatch,
  ProjectSummary,
  RunDetail,
  SessionOut,
  SessionPatch,
} from "./schema.gen";

export type {
  Findings,
  ModelChoice,
  Plan,
  PlanProposal,
  PlanVersion,
  ProjectOut,
  ProjectSummary,
  RunDetail,
  RunSummary,
  Said,
  SessionOut,
  SessionSummary,
  Source,
} from "./schema.gen";
/** One line of a run's log as the node reports it. A bundle's events are another format. */
export type LiveEvent = Event;

export class NoNode extends Error {
  constructor() {
    super(
      "No node answers at /api on this site. Projects and sessions are on a node's own address, " +
        "or, in development, on the dev server while `just api` runs.",
    );
    this.name = "NoNode";
  }
}

// The node's API on this page's own origin: Caddy sends /api to it, and in development Vite's
// proxy does (vite.config.ts).
async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, init);
  // A static host answers an unknown address with the app's own index.html.
  if (response.headers.get("content-type")?.includes("text/html")) throw new NoNode();
  // The registry serves this build and answers any /api path it does not route with a bare
  // "not found". A node's own 404s name the object ("no project X").
  if (response.status === 404 && (await response.clone().text()).includes('"not found"')) {
    throw new NoNode();
  }
  if (!response.ok) {
    throw await refusal(response, `The node's API answered HTTP ${response.status}.`);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

function send(method: string, body?: unknown): RequestInit {
  return {
    method,
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  };
}

const at = (id: string) => encodeURIComponent(id);

export const listProjects = (archived = false) =>
  call<ProjectSummary[]>(`/projects?archived=${archived}`);
export const getProject = (id: string) => call<ProjectOut>(`/projects/${at(id)}`);
export const createProject = (name: string) =>
  call<ProjectOut>("/projects", send("POST", { name }));
export const updateProject = (id: string, patch: ProjectPatch) =>
  call<ProjectOut>(`/projects/${at(id)}`, send("PATCH", patch));
export const deleteProject = (id: string) => call<void>(`/projects/${at(id)}`, send("DELETE"));

export const listModels = () => call<ModelChoice[]>("/models");
// The lead titles an untitled session after the owner's first message.
export const createSession = (projectId: string, model: string) =>
  call<SessionOut>(`/projects/${at(projectId)}/sessions`, send("POST", { model, title: "" }));
export const getSession = (id: string) => call<SessionOut>(`/sessions/${at(id)}`);
export const updateSession = (id: string, patch: SessionPatch) =>
  call<SessionOut>(`/sessions/${at(id)}`, send("PATCH", patch));
export const deleteSession = (id: string) => call<void>(`/sessions/${at(id)}`, send("DELETE"));
export const say = (id: string, text: string) =>
  call<SessionOut>(`/sessions/${at(id)}/messages`, send("POST", { text }));
export const editPlan = (id: string, plan: PlanProposal) =>
  call<SessionOut>(`/sessions/${at(id)}/plan`, send("PUT", plan));
/** Approves the version the owner saw. The API refuses it when another version now waits. */
export const approve = (id: string, version: number) =>
  call<SessionOut>(`/sessions/${at(id)}/approve`, send("POST", { version }));

export const getRun = (id: string) => call<RunDetail>(`/runs/${at(id)}`);
/** The owner's answer to something the lead asked for beyond the plan or the run's limits. */
export const answerRequest = (runId: string, id: number, approve: boolean) =>
  call<RunDetail>(`/runs/${at(runId)}/requests/${id}`, send("POST", { approve }));
export const draftTestRun = (runId: string) =>
  call<SessionOut>(`/runs/${at(runId)}/test`, send("POST"));

// GET /api/runs/{id}/events answers at most this many events after `after` (api/app/routes.py).
const EVENTS_PAGE = 500;

/** Every event of a run after `after`, asked for a page at a time. */
export async function eventsAfter(id: string, after: number): Promise<LiveEvent[]> {
  const found: LiveEvent[] = [];
  let cursor = after;
  let page: LiveEvent[];
  do {
    page = await call<LiveEvent[]>(`/runs/${at(id)}/events?after=${cursor}`);
    found.push(...page);
    cursor = page.at(-1)?.seq ?? cursor;
  } while (page.length === EVENTS_PAGE);
  return found;
}

export const projectsQuery = (archived: boolean) =>
  queryOptions({
    queryKey: ["projects", archived],
    queryFn: () => listProjects(archived),
    staleTime: 0,
  });

export const projectQuery = (id: string) =>
  queryOptions({
    queryKey: ["project", id],
    queryFn: () => getProject(id),
    staleTime: 0,
    refetchInterval: 10_000,
  });

export const modelsQuery = queryOptions({ queryKey: ["models"], queryFn: listModels });

// "lead-session": the sign-in session of net/oauth.ts is under "session".
export const leadSessionQuery = (id: string) =>
  queryOptions({
    queryKey: ["lead-session", id],
    queryFn: () => getSession(id),
    staleTime: 0,
    refetchInterval: (query) => sessionPollMs(query.state.data),
  });

export const runQuery = (id: string) =>
  queryOptions({
    queryKey: ["live-run", id],
    queryFn: () => getRun(id),
    staleTime: 0,
    refetchInterval: (query) => (isLive(query.state.data) ? LIVE_MS : false),
  });

/** A run's events, kept across fetches: each fetch asks only for those after the last one held. */
export function runEventsQuery(queryClient: QueryClient, id: string) {
  const queryKey = ["live-run-events", id];
  return queryOptions({
    queryKey,
    queryFn: async () => {
      const held = queryClient.getQueryData<LiveEvent[]>(queryKey) ?? [];
      return [...held, ...(await eventsAfter(id, held.at(-1)?.seq ?? 0))];
    },
    staleTime: 0,
  });
}
