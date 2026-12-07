/* Generated from openapi.json by pnpm types. Do not edit. */

export interface Api {}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Approve".
 */
export interface Approve {
  version: number;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "AttestIn".
 */
export interface AttestIn {
  uri: string;
  cid: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Attestation".
 */
export interface Attestation {
  state: "none" | "draft" | "queued" | "written";
  uri: string | null;
  error: string | null;
}
/**
 * A change the lead made to the run's compute, with its reason.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "DecisionOut".
 */
export interface DecisionOut {
  id: number;
  at: string;
  tool: string;
  reason: string;
  track?: string | null;
  vm?: string | null;
  gpu_shares?: number | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "DesktopOut".
 */
export interface DesktopOut {
  url: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Event".
 */
export interface Event {
  seq: number;
  ts: string;
  source: "agent" | "run" | "web";
  track?: string | null;
  type: string;
  message: string;
  experiment_id?: string | null;
  status?: string | null;
  name?: string | null;
  value?: number | null;
  gpu_seconds?: number | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "ExperimentResult".
 */
export interface ExperimentResult {
  id: string;
  metrics: Metric[];
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Metric".
 */
export interface Metric {
  id?: string | null;
  name: string;
  value: number;
  baseline?: number | null;
  job_id?: string | null;
  artifact?: {
    [k: string]: unknown;
  } | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Failure".
 */
export interface Failure {
  stage: string;
  service: string;
  message: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Findings".
 */
export interface Findings {
  hypotheses: HypothesisVerdict[];
  experiments: ExperimentResult[];
  report_md: string;
  next_directions: string[];
  provenance?: Provenance | null;
  media: Media[];
  gate?: Gate | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "HypothesisVerdict".
 */
export interface HypothesisVerdict {
  id: string;
  verdict: "supported" | "refuted" | "inconclusive";
  evidence: string;
  computed: boolean;
  agent_note?: string | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Provenance".
 */
export interface Provenance {
  jobs: Job[];
  metrics: Metric[];
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Job".
 */
export interface Job {
  job_id: string;
  experiment_id: string;
  kind: "cpu" | "gpu" | "web";
  command: string;
  inputs: JobFile[];
  started_at: string;
  ended_at: string;
  exit_code: number;
  gpu_seconds: number;
  log_path: string;
  outputs: JobFile[];
  log_tail: string[];
  track?: string | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "JobFile".
 */
export interface JobFile {
  path: string;
  sha256?: string | null;
  bytes: number;
}
/**
 * A video an experiment rendered; url is served by the API behind the site's login.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Media".
 */
export interface Media {
  experiment_id: string;
  name: string;
  url: string;
  sha256: string;
  bytes: number;
  job_id: string | null;
}
/**
 * What the API's own run of the evidence gate found when the run settled.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Gate".
 */
export interface Gate {
  passed: boolean;
  checks: string[];
  problems: string[];
}
/**
 * The GPU box as its owner sees it. `managed` is false for a fixed box at GPU_HOST, which
 * the API neither starts nor stops; `problems` are doctor's from the last check.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "GpuBox".
 */
export interface GpuBox {
  managed: boolean;
  state: "off" | "starting" | "ready" | "stopping";
  generation: number;
  ready_at?: string | null;
  busy_at?: string | null;
  idle_minutes: number;
  keep_warm_until?: string | null;
  problems: string[];
  error?: string | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "HTTPValidationError".
 */
export interface HTTPValidationError {
  detail?: ValidationError[];
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "ValidationError".
 */
export interface ValidationError {
  loc: (string | number)[];
  msg: string;
  type: string;
  input?: unknown;
  ctx?: {};
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Hypothesis".
 */
export interface Hypothesis {
  id: string;
  text: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "KeepWarm".
 */
export interface KeepWarm {
  hours: number;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "LicenceIn".
 */
export interface LicenceIn {
  license: string;
}
/**
 * Shown with the plan, enforced by the harness.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Limits".
 */
export interface Limits {
  gpu_budget_seconds: number;
  cpu_job_seconds: number;
  jobs_per_experiment: number;
  identical_failures: number;
  agent_turns: number;
  wall_clock_seconds: number;
  no_progress_seconds: number;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "ModelChoice".
 */
export interface ModelChoice {
  id: string;
  provider: string;
  name: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "NewProject".
 */
export interface NewProject {
  name: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "NewSession".
 */
export interface NewSession {
  model: string;
  title: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "NodeFile".
 */
export interface NodeFile {
  path: string;
  bytes: number;
  mime_type: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "NodeRun".
 */
export interface NodeRun {
  id: string;
  question: string;
  kind: string;
  origin: string;
  status: string;
  license: string | null;
  published: StrongRef | null;
  problems: string[];
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "StrongRef".
 */
export interface StrongRef {
  uri: string;
  cid: string;
}
/**
 * What decides one hypothesis of a test run. The evidence gate validates how rules fit the
 * plan; this model only fixes their shape.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "PassRule".
 */
export interface PassRule {
  hypothesis: string;
  experiment: string;
  metric: string;
  compare_to: string;
  better: "higher" | "lower";
  seeds: number;
  supported: Supported;
  refuted: Refuted;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Supported".
 */
export interface Supported {
  mean_gain_min: number;
  every_seed_improves: boolean;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Refuted".
 */
export interface Refuted {
  mean_gain_max: number;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Plan".
 */
export interface Plan {
  version: number;
  kind: "explore" | "test";
  intent: string;
  hypotheses: Hypothesis[];
  experiments: PlannedExperiment[];
  pass_rules: PassRule[];
  vms: PlannedVm[];
  tracks: PlannedTrack[];
  approved_at?: string | null;
  rules_sha256?: string | null;
  limits: Limits;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "PlannedExperiment".
 */
export interface PlannedExperiment {
  id: string;
  hypothesis_id: string;
  title: string;
  measures: string;
  est_gpu_minutes: number;
}
/**
 * A sandbox VM the plan opens. Its workspaces are the tracks that name it.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "PlannedVm".
 */
export interface PlannedVm {
  id: string;
  size: "small" | "default" | "large";
  reason: string;
}
/**
 * One line of the plan: one agent in one workspace, the CPU and memory it takes from its VM,
 * and the most GPU shares (quarter GPUs) its jobs may hold at once.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "PlannedTrack".
 */
export interface PlannedTrack {
  id: string;
  title: string;
  brief: string;
  /**
   * @minItems 1
   */
  experiments: [string, ...string[]];
  vm: string;
  cpus: number;
  memory_gb: number;
  gpu_shares: number;
  harness: "claude" | "pi";
  model?: string | null;
  reason: string;
}
/**
 * A plan as the lead proposes it and the owner edits it. Limits come from its estimates.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "PlanProposal".
 */
export interface PlanProposal {
  intent: string;
  hypotheses: Hypothesis[];
  experiments: PlannedExperiment[];
  pass_rules: PassRule[];
  vms: PlannedVm[];
  tracks: PlannedTrack[];
  kind: "explore" | "test";
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "PlanVersion".
 */
export interface PlanVersion {
  version: number;
  author: "lead" | "owner";
  status: "proposed" | "superseded" | "approved";
  run_id?: string | null;
  plan: Plan;
}
/**
 * A post on a run's board. `track` is None for the lead; `to` is the one track a message
 * is for, or "lead".
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "PostOut".
 */
export interface PostOut {
  id: string;
  at: string;
  track?: string | null;
  kind: "finding" | "dataset" | "request" | "warning" | "proposal" | "message";
  text: string;
  to?: string | null;
  name?: string | null;
  answer?: ("accepted" | "merged" | "jobs" | "rejected") | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Preview".
 */
export interface Preview {
  id: string;
  question: string;
  kind: string;
  origin: string;
  status: string;
  license: string | null;
  published: StrongRef | null;
  problems: string[];
  node: string | null;
  created_at: string | null;
  fork_of: StrongRef | null;
  reproduces: StrongRef | null;
  files: NodeFile[];
  total_bytes: number;
  left_out: string[];
  can_rebuild: boolean;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "ProjectOut".
 */
export interface ProjectOut {
  id: string;
  name: string;
  archived: boolean;
  created_at: string;
  sessions: SessionSummary[];
  runs: RunSummary[];
  sources: Source[];
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "SessionSummary".
 */
export interface SessionSummary {
  id: string;
  project_id: string;
  title: string;
  model: string;
  archived: boolean;
  created_at: string;
  working: boolean;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "RunSummary".
 */
export interface RunSummary {
  id: string;
  session_id: string;
  question: string;
  kind: "explore" | "test";
  status: "starting" | "running" | "done" | "failed";
  started_at: string;
  ended_at?: string | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Source".
 */
export interface Source {
  id: string;
  url: string;
  title: string;
  published_at?: string | null;
  claim: string;
  method: string;
  key_numbers: string;
  quote: string;
  fetched_url?: string | null;
  chars: number;
  sha256?: string | null;
  sections_found: string[];
  read_depth: "full" | "abstract";
  quote_verified: boolean;
  relevance?: number | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "ProjectPatch".
 */
export interface ProjectPatch {
  name?: string | null;
  archived?: boolean | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "ProjectSummary".
 */
export interface ProjectSummary {
  id: string;
  name: string;
  archived: boolean;
  created_at: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "RequestAnswer".
 */
export interface RequestAnswer {
  approve: boolean;
}
/**
 * Something the lead asked for beyond the approved plan or the run's limits, and the
 * owner's answer.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "RequestOut".
 */
export interface RequestOut {
  id: number;
  asked_at: string;
  kind: "track" | "gpu_shares" | "gpu_seconds" | "model_tokens" | "web_calls";
  what: string;
  reason: string;
  status: "waiting" | "approved" | "refused" | "expired";
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "RunDetail".
 */
export interface RunDetail {
  status: "starting" | "running" | "done" | "failed";
  started_at: string;
  ended_at?: string | null;
  last_event_at?: string | null;
  stalled: boolean;
  gpu_seconds: number;
  gpu_budget_seconds: number;
  experiments: RunExperiment[];
  id: string;
  project_id: string;
  session_id: string;
  question: string;
  plan: Plan;
  failure?: Failure | null;
  findings?: Findings | null;
  vms: VmOut[];
  tracks: TrackOut[];
  decisions: DecisionOut[];
  board: PostOut[];
  requests: RequestOut[];
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "RunExperiment".
 */
export interface RunExperiment {
  id: string;
  status: "pending" | "running" | "done" | "failed";
  gpu_seconds: number;
  metrics: Metric[];
  track?: string | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "VmOut".
 */
export interface VmOut {
  id: string;
  size: string;
  state: "planned" | "wanted" | "open" | "failed" | "closing" | "closed";
  error?: string | null;
}
/**
 * A track as the owner sees it. Its token stays in the API.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "TrackOut".
 */
export interface TrackOut {
  id: string;
  title: string;
  vm: string;
  cpus: number;
  memory_gb: number;
  gpu_shares: number;
  status: "planned" | "wanted" | "starting" | "running" | "stopping" | "ended";
  outcome?: ("done" | "failed" | "stopped") | null;
  failure?: Failure | null;
  started_at?: string | null;
  ended_at?: string | null;
}
/**
 * One line of a session's conversation, built from its inbox and its turns.
 *
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Said".
 */
export interface Said {
  kind: "owner" | "event" | "lead" | "tool" | "note";
  text: string;
  turn?: number | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "Say".
 */
export interface Say {
  text: string;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "SessionOut".
 */
export interface SessionOut {
  id: string;
  project_id: string;
  title: string;
  model: string;
  archived: boolean;
  created_at: string;
  working: boolean;
  conversation: Said[];
  runs: RunSummary[];
  tokens_used: number;
  plan?: PlanVersion | null;
}
/**
 * This interface was referenced by `Api`'s JSON-Schema
 * via the `definition` "SessionPatch".
 */
export interface SessionPatch {
  title?: string | null;
  archived?: boolean | null;
}
