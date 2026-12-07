/* Generated from bundle/schema by pnpm types. Do not edit. */

export type Time = string;
export type TimeOrNull = null | Time;
export type Sha256 = string;
export type Did = string;

export interface AtelierRunBundleVersion1 {
  schema_version: 1;
  id: string;
  origin: "atelier" | "hackathon" | "contributed" | "example";
  kind: "explore" | "test";
  project: {
    name: string;
  };
  question: string;
  status: "done" | "failed";
  created_at: Time;
  started_at: TimeOrNull;
  ended_at: TimeOrNull;
  failure: null | {
    stage: string;
    service: string;
    message: string;
  };
  models: {
    lead: string | null;
    agents: string[];
  };
  harness_version: string;
  sources: Source[];
  plan: Plan;
  tracks: Track[];
  experiments: Experiment[];
  jobs: Job[];
  metrics: Metric[];
  verdicts: Verdict[];
  report_md: string;
  next_directions: string[];
  board: Post[];
  decisions: Decision[];
  samples: Sample[];
  usage: Usage;
  media: Media[];
  license: string | null;
  node: null | Did;
  fork_of: null | StrongRef;
  reproduces: null | StrongRef;
  reproduction: null | Reproduction;
  code: CodeFile[];
}
export interface Source {
  id: string;
  url: string;
  fetched_url?: string | null;
  title: string;
  published_at?: string | null;
  claim?: string | null;
  method?: string | null;
  key_numbers?: string | null;
  quote: string;
  quote_verified: boolean;
  chars: number;
  sha256: Sha256;
  sections_found?: string[] | null;
  read_depth: "full" | "abstract";
  relevance?: number | null;
}
export interface Plan {
  version: number;
  approved_at: TimeOrNull;
  rules_sha256: null | Sha256;
  intent: string;
  hypotheses: {
    id: string;
    text: string;
  }[];
  experiments: {
    id: string;
    hypothesis_id: string;
    title: string;
    measures: string;
    est_gpu_minutes?: number;
  }[];
  pass_rules: {
    hypothesis: string;
    experiment: string;
    metric: string;
    compare_to: string;
    better: "higher" | "lower";
    seeds: number;
    supported: {};
    refuted: {};
  }[];
  compute: {
    vms: {}[];
    gpu_shares: number;
  };
  limits: {
    [k: string]: number;
  };
}
export interface Track {
  id: string;
  title: string;
  status: string;
  agent: {
    harness: string;
    model: string | null;
  };
  workspace: {} | null;
}
export interface Experiment {
  id: string;
  track_id: string | null;
  status: string;
  gpu_seconds: number;
}
export interface Job {
  id: string;
  experiment_id: string;
  track_id: string | null;
  kind: "cpu" | "gpu" | "sim" | "web" | "serve";
  command: string;
  inputs: File[];
  outputs: File[];
  exit_code: number | null;
  gpu_seconds: number;
  started_at: TimeOrNull;
  ended_at: TimeOrNull;
  log_tail: string[];
}
export interface File {
  path: string;
  sha256: null | Sha256;
  bytes: number;
}
export interface Metric {
  id: string;
  experiment_id: string;
  name: string;
  value: number;
  baseline: number | null;
  job_id: string | null;
}
export interface Verdict {
  hypothesis_id: string;
  verdict: "supported" | "refuted" | "inconclusive";
  computed: boolean;
  evidence: string;
  agent_note: string | null;
}
export interface Post {
  id: string;
  ts: Time;
  track_id: string | null;
  kind: "finding" | "dataset" | "request" | "warning" | "proposal" | "message";
  text: string;
  to: string | null;
}
export interface Decision {
  ts: Time;
  tool: string;
  reason: string;
  detail: {};
}
export interface Sample {
  prompt: string;
  answers: {
    [k: string]: string;
  };
}
export interface Usage {
  gpu_seconds: number | null;
  web_calls: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
  wall_seconds: number | null;
}
export interface Media {
  experiment_id: string;
  name: string;
  path: string;
  sha256: Sha256;
  bytes: number;
  job_id: string | null;
}
export interface StrongRef {
  uri: string;
  cid: string;
}
export interface Reproduction {
  kind: "rerun" | "replicate";
  outcome: "reproduced" | "partial" | "not_reproduced" | "inconclusive";
  metrics: {
    metric: string;
    original: number;
    reproduced: number | null;
    tolerance: number;
    within: boolean;
  }[];
}
export interface CodeFile {
  path: string;
  sha256: Sha256;
  bytes: number;
}
export interface AtelierRunEventVersion1 {
  schema_version: 1;
  seq: number;
  ts: string;
  track: string | null;
  source: "lead" | "agent" | "run" | "web";
  type: string;
  message: string;
  name?: string;
  experiment_id?: string;
  job_id?: string;
  status?: string;
  value?: number;
  gpu_seconds?: number;
}
