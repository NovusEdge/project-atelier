import { vi } from "vitest";
import type {
  Findings,
  LiveEvent,
  ModelChoice,
  Plan,
  PlanVersion,
  ProjectOut,
  ProjectSummary,
  RunDetail,
  RunSummary,
  SessionOut,
} from "../api/client";

/** One request the fake node received. */
export type Asked = { method: string; url: string; body: unknown };

/**
 * Stands in for the node's API. `answers` maps "METHOD /api/path?query" to a body sent as JSON,
 * or to a Response sent as it is. Anything else gets a 404. Returns every request it received.
 */
export function serveNode(answers: Record<string, unknown>): Asked[] {
  const asked: Asked[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    asked.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const answer = answers[`${method} ${url}`];
    if (answer instanceof Response) return answer.clone();
    if (answer === undefined) return Response.json({ detail: "not found" }, { status: 404 });
    return Response.json(answer);
  });
  return asked;
}

// Made-up example data: no hackathon run's id, question or report belongs in here.
export const AT = "2026-12-06T10:00:00Z";
export const PROJECT_ID = "0000000000a1";
export const SESSION_ID = "0000000000b1";
export const RUN_ID = "0000000000c1";
const QUESTION = "Example: do the tuned gains keep a heavy cart balanced longer?";

export const MODELS: ModelChoice[] = [
  { id: "verda:example-fast", provider: "verda", name: "example-fast" },
  { id: "anthropic:example-large", provider: "anthropic", name: "example-large" },
];

export const PLAN: Plan = {
  version: 2,
  kind: "test",
  intent: QUESTION,
  hypotheses: [{ id: "H1", text: "The tuned gains keep the heavy cart balanced longer." }],
  experiments: [
    {
      id: "E1",
      hypothesis_id: "H1",
      title: "Balance the heavy cart with both sets of gains",
      measures: "seconds_balanced",
      est_gpu_minutes: 2,
    },
  ],
  pass_rules: [
    {
      hypothesis: "H1",
      experiment: "E1",
      metric: "seconds_balanced",
      compare_to: "default_gains",
      better: "higher",
      seeds: 3,
      supported: { mean_gain_min: 1.5, every_seed_improves: true },
      refuted: { mean_gain_max: 0.25 },
    },
  ],
  vms: [{ id: "V1", size: "default", reason: "Example: one VM." }],
  tracks: [
    {
      id: "T1",
      title: "The whole plan",
      brief: "Example: run every experiment.",
      experiments: ["E1"],
      vm: "V1",
      cpus: 3,
      memory_gb: 6,
      gpu_shares: 4,
      harness: "claude",
      reason: "Example: one track.",
    },
  ],
  approved_at: null,
  rules_sha256: null,
  limits: {
    gpu_budget_seconds: 204,
    cpu_job_seconds: 600,
    jobs_per_experiment: 3,
    identical_failures: 2,
    agent_turns: 60,
    wall_clock_seconds: 1500,
    no_progress_seconds: 480,
  },
};

/** Version 2 of the plan, the owner's edit of the lead's version 1, waiting for approval. */
export const PLAN_VERSION: PlanVersion = {
  version: 2,
  author: "owner",
  status: "proposed",
  run_id: null,
  plan: PLAN,
};

export const RUN_SUMMARY: RunSummary = {
  id: RUN_ID,
  session_id: SESSION_ID,
  question: QUESTION,
  kind: "test",
  status: "running",
  started_at: AT,
  ended_at: null,
};

export function session(over: Partial<SessionOut> = {}): SessionOut {
  return {
    id: SESSION_ID,
    project_id: PROJECT_ID,
    title: QUESTION,
    model: MODELS[0].id,
    archived: false,
    created_at: AT,
    working: false,
    conversation: [
      { kind: "owner", text: QUESTION, turn: 1 },
      { kind: "tool", text: "search(query='heavy cart balance gains')", turn: 1 },
      { kind: "lead", text: "I read [S1] past its abstract and propose plan version 1.", turn: 1 },
    ],
    runs: [],
    tokens_used: 91_234,
    plan: PLAN_VERSION,
    ...over,
  };
}

export const PROJECT_SUMMARY: ProjectSummary = {
  id: PROJECT_ID,
  name: "Example project: balancing a heavy cart",
  archived: false,
  created_at: AT,
};

export const PROJECT: ProjectOut = {
  ...PROJECT_SUMMARY,
  sessions: [
    {
      id: SESSION_ID,
      project_id: PROJECT_ID,
      title: QUESTION,
      model: MODELS[0].id,
      archived: false,
      created_at: AT,
      working: true,
    },
  ],
  runs: [RUN_SUMMARY],
  sources: [
    {
      id: "S1",
      url: "https://example.org/heavy-cart",
      title: "Example paper: balancing a heavy cart",
      claim: "Example claim.",
      method: "Example method.",
      key_numbers: "",
      quote: "Example quote from the paper.",
      chars: 1200,
      sections_found: ["Abstract", "Method"],
      read_depth: "full",
      quote_verified: true,
    },
  ],
};

export function run(over: Partial<RunDetail> = {}): RunDetail {
  return {
    id: RUN_ID,
    project_id: PROJECT_ID,
    session_id: SESSION_ID,
    question: QUESTION,
    plan: { ...PLAN, approved_at: AT, rules_sha256: "0".repeat(64) },
    status: "running",
    started_at: AT,
    ended_at: null,
    last_event_at: AT,
    stalled: false,
    gpu_seconds: 42,
    gpu_budget_seconds: 204,
    experiments: [
      {
        id: "E1",
        status: "running",
        gpu_seconds: 42,
        metrics: [{ id: "E1:seconds_balanced_seed1", name: "seconds_balanced_seed1", value: 8.5 }],
      },
    ],
    vms: [],
    tracks: [],
    decisions: [],
    board: [],
    requests: [],
    failure: null,
    findings: null,
    ...over,
  };
}

export const COORDINATION: Pick<RunDetail, "board" | "requests"> = {
  board: [
    {
      id: "B1",
      at: AT,
      track: "T2",
      kind: "proposal",
      text: "Push force: sweep the push.",
      to: null,
      name: null,
      answer: "accepted",
    },
  ],
  requests: [
    {
      id: 1,
      asked_at: AT,
      kind: "web_calls",
      what: "30 more web calls",
      reason: "T1 reads long papers.",
      status: "waiting",
    },
  ],
};

export const COMPUTE: Pick<RunDetail, "vms" | "tracks" | "decisions"> = {
  vms: [{ id: "V1", size: "default", state: "open", error: null }],
  tracks: [
    {
      id: "T1",
      title: "Balance the heavy cart",
      vm: "V1",
      cpus: 3,
      memory_gb: 6,
      gpu_shares: 0,
      status: "running",
      outcome: null,
      failure: null,
      started_at: AT,
      ended_at: null,
    },
  ],
  decisions: [
    { id: 1, at: AT, tool: "start_agent", reason: "The VM is up.", track: "T1", vm: "V1" },
    { id: 2, at: AT, tool: "set_gpu_shares", reason: "Give it more.", track: "T1", gpu_shares: 2 },
    { id: 3, at: AT, tool: "finish_run", reason: "Done." },
  ],
};

export const FINDINGS: Findings = {
  hypotheses: [
    {
      id: "H1",
      verdict: "supported",
      evidence: "Every seed balanced longer [E1:seconds_balanced].",
      computed: true,
      agent_note: null,
    },
  ],
  experiments: [],
  report_md: "The tuned gains held the heavy cart for [E1:seconds_balanced] seconds.",
  next_directions: [],
  provenance: {
    jobs: [],
    metrics: [{ id: "E1:seconds_balanced", name: "seconds_balanced", value: 9.75, baseline: 3.25 }],
  },
  media: [],
};

export const EVENTS: LiveEvent[] = [
  {
    seq: 7,
    ts: AT,
    source: "run",
    type: "approved",
    message: "The plan is approved and its pass rules are frozen.",
  },
  {
    seq: 8,
    ts: AT,
    source: "agent",
    type: "text",
    message: "Running the heavy cart with the tuned gains.",
  },
];
