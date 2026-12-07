"""The web contract. `openapi.json` is generated from these models."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RunStatus = Literal["starting", "running", "done", "failed"]
ExperimentStatus = Literal["pending", "running", "done", "failed"]
Verdict = Literal["supported", "refuted", "inconclusive"]
RunKind = Literal["explore", "test"]


class Failure(BaseModel):
    stage: str
    service: str
    message: str


class Source(BaseModel):
    id: str  # "S1", "S2", ... in the order the project's reading list gained them
    url: str
    title: str
    published_at: datetime | None = None
    claim: str
    method: str
    key_numbers: str
    quote: str
    # What was actually read: the URL fetched, the text's size and hash,
    # the section headings found, and whether the quote appears in that text.
    fetched_url: str | None = None
    chars: int = 0
    sha256: str | None = None
    sections_found: list[str] = []
    read_depth: Literal["full", "abstract"] = "abstract"
    quote_verified: bool = False
    relevance: int | None = None  # 0-10 against the plan's intent


class Hypothesis(BaseModel):
    id: str
    text: str


class PlannedExperiment(BaseModel):
    id: str
    hypothesis_id: str
    title: str
    measures: str
    est_gpu_minutes: int = Field(ge=0, le=20)


VmSize = Literal["small", "default", "large"]


class PlannedVm(BaseModel):
    """A sandbox VM the plan opens. Its workspaces are the tracks that name it."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^V[1-9]$")
    size: VmSize = "default"
    reason: str = Field(min_length=1, max_length=500)


class PlannedTrack(BaseModel):
    """One line of the plan: one agent in one workspace, the CPU and memory it takes from its VM,
    and the most GPU shares (quarter GPUs) its jobs may hold at once."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^T[1-6]$")
    title: str = Field(min_length=1, max_length=120)
    brief: str = Field(min_length=1, max_length=2000)
    experiments: list[str] = Field(min_length=1)
    vm: str
    cpus: float = Field(gt=0, le=8)
    memory_gb: int = Field(ge=1, le=16)
    gpu_shares: int = Field(0, ge=0, le=4)
    harness: Literal["claude", "pi"] = "claude"
    # A pi track names one of the picker's Verda models, such as verda:glm-5-4. A Claude Code
    # track runs the node's AGENT_MODEL and names none.
    model: str | None = Field(None, max_length=120)
    reason: str = Field(min_length=1, max_length=500)


class NewTrack(BaseModel):
    """A track the lead makes of a proposal: one hypothesis and one experiment, the slice of one
    of the run's VMs it takes, and its GPU shares. It lives here, not in coordinate.py: the lead's
    tool annotation names it when lead is built, and coordinate imports board, which imports
    lead."""

    title: str = Field(min_length=1, max_length=120)
    brief: str = Field(min_length=1, max_length=2000)
    hypothesis: str = Field(min_length=1, max_length=500)
    experiment: str = Field(min_length=1, max_length=120)
    measures: str = Field(min_length=1, max_length=64)
    vm: str = Field(pattern=r"^V[1-9]$")
    cpus: float = Field(gt=0, le=8)
    memory_gb: int = Field(ge=1, le=16)
    gpu_shares: int = Field(0, ge=0, le=4)
    # As a plan's experiment takes it: a value PlannedExperiment refuses would break run.plan.
    est_gpu_minutes: int = Field(1, ge=1, le=20)


class Limits(BaseModel):
    """Shown with the plan, enforced by the harness."""

    gpu_budget_seconds: int
    cpu_job_seconds: int = 600
    jobs_per_experiment: int = 3
    identical_failures: int = 2
    agent_turns: int = 60
    wall_clock_seconds: int = 25 * 60
    no_progress_seconds: int = 8 * 60


class Supported(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mean_gain_min: float
    every_seed_improves: bool = False


class Refuted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mean_gain_max: float


class PassRule(BaseModel):
    """What decides one hypothesis of a test run. The evidence gate validates how rules fit the
    plan; this model only fixes their shape."""

    model_config = ConfigDict(extra="forbid")

    hypothesis: str
    experiment: str
    metric: str
    compare_to: str
    better: Literal["higher", "lower"]
    seeds: int = Field(ge=1)
    supported: Supported
    refuted: Refuted


class Plan(BaseModel):
    version: int = 1
    kind: RunKind = "explore"
    intent: str
    hypotheses: list[Hypothesis]
    experiments: list[PlannedExperiment]
    pass_rules: list[PassRule] = []
    # The compute approval approves. to_plan always fills both; a plan stored before tracks has
    # neither.
    vms: list[PlannedVm] = []
    tracks: list[PlannedTrack] = []
    # Set at approval. The hash is of the pass rules, and is null for an explore run.
    approved_at: datetime | None = None
    rules_sha256: str | None = None
    limits: Limits


class Metric(BaseModel):
    id: str | None = None  # "E1:exact_match"
    name: str
    value: float
    baseline: float | None = None
    job_id: str | None = None
    # Where atelier metric read the number: path, sha256, key and baseline_key.
    artifact: dict | None = None


class RunExperiment(BaseModel):
    id: str
    status: ExperimentStatus
    gpu_seconds: float = 0
    metrics: list[Metric] = []
    track: str | None = None


class Run(BaseModel):
    status: RunStatus
    started_at: datetime
    ended_at: datetime | None = None
    last_event_at: datetime | None = None
    stalled: bool = False
    gpu_seconds: float = 0
    gpu_budget_seconds: int
    experiments: list[RunExperiment] = []


class HypothesisVerdict(BaseModel):
    id: str
    verdict: Verdict
    evidence: str
    computed: bool = False  # true when a pass rule gave the verdict
    agent_note: str | None = None  # the agent's own reading, where it differs from a computed one


class ExperimentResult(BaseModel):
    id: str
    metrics: list[Metric]


class JobFile(BaseModel):
    path: str
    sha256: str | None = None  # None for files of 1 MB or more
    bytes: int


class Job(BaseModel):
    job_id: str
    experiment_id: str
    kind: Literal["cpu", "gpu", "web"]
    command: str
    inputs: list[JobFile]
    started_at: datetime
    ended_at: datetime
    exit_code: int
    gpu_seconds: float
    log_path: str
    outputs: list[JobFile]
    log_tail: list[str] = []
    track: str | None = None


class Provenance(BaseModel):
    jobs: list[Job]
    metrics: list[Metric]


class Media(BaseModel):
    """A video an experiment rendered; url is served by the API behind the site's login."""

    experiment_id: str
    name: str
    url: str
    sha256: str
    bytes: int
    job_id: str | None  # the job whose outputs list this sha256


class Gate(BaseModel):
    """What the API's own run of the evidence gate found when the run settled."""

    passed: bool
    checks: list[str]  # the checks that were applied
    problems: list[str]


class Findings(BaseModel):
    hypotheses: list[HypothesisVerdict]
    experiments: list[ExperimentResult]
    report_md: str
    next_directions: list[str]
    provenance: Provenance | None = None
    media: list[Media] = []
    gate: Gate | None = None


class VmOut(BaseModel):
    id: str
    size: str
    state: Literal["planned", "wanted", "open", "failed", "closing", "closed"]
    error: str | None = None


class TrackOut(BaseModel):
    """A track as the owner sees it. Its token stays in the API."""

    id: str
    title: str
    vm: str
    cpus: float
    memory_gb: int
    gpu_shares: int
    status: Literal["planned", "wanted", "starting", "running", "stopping", "ended"]
    outcome: Literal["done", "failed", "stopped"] | None = None
    failure: Failure | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None


class DecisionOut(BaseModel):
    """A change the lead made to the run's compute, with its reason."""

    id: int
    at: datetime
    tool: str
    reason: str
    track: str | None = None
    vm: str | None = None
    gpu_shares: int | None = None  # the count a set_gpu_shares decision set


class RequestAnswer(BaseModel):
    approve: bool


class PostOut(BaseModel):
    """A post on a run's board. `track` is None for the lead; `to` is the one track a message
    is for, or "lead"."""

    id: str
    at: datetime
    track: str | None = None
    kind: Literal["finding", "dataset", "request", "warning", "proposal", "message"]
    text: str
    to: str | None = None
    name: str | None = None
    answer: Literal["accepted", "merged", "jobs", "rejected"] | None = None


class RequestOut(BaseModel):
    """Something the lead asked for beyond the approved plan or the run's limits, and the
    owner's answer."""

    id: int
    asked_at: datetime
    kind: Literal["track", "gpu_shares", "gpu_seconds", "model_tokens", "web_calls"]
    what: str
    reason: str
    status: Literal["waiting", "approved", "refused", "expired"]


class RunDetail(Run):
    id: str
    project_id: str
    session_id: str
    question: str
    plan: Plan
    failure: Failure | None = None
    findings: Findings | None = None
    vms: list[VmOut] = []
    tracks: list[TrackOut] = []
    decisions: list[DecisionOut] = []
    board: list[PostOut] = []
    requests: list[RequestOut] = []


class RunSummary(BaseModel):
    id: str
    session_id: str
    question: str
    kind: RunKind
    status: RunStatus
    started_at: datetime
    ended_at: datetime | None = None


class ModelChoice(BaseModel):
    id: str  # what a new session names, "verda:glm-5-4"
    provider: str
    name: str


class NewProject(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ProjectPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    archived: bool | None = None


class ProjectSummary(BaseModel):
    id: str
    name: str
    archived: bool
    created_at: datetime


class NewSession(BaseModel):
    model: str
    title: str = Field("", max_length=200)


class SessionPatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    archived: bool | None = None


class SessionSummary(BaseModel):
    id: str
    project_id: str
    title: str
    model: str
    archived: bool
    created_at: datetime
    working: bool  # a turn of the lead is running


class PlanVersion(BaseModel):
    version: int
    author: Literal["lead", "owner"]
    status: Literal["proposed", "superseded", "approved"]
    run_id: str | None = None
    plan: Plan


class Approve(BaseModel):
    version: int  # the version the owner saw; a newer one waiting is not approved by mistake


class Said(BaseModel):
    """One line of a session's conversation, built from its inbox and its turns."""

    kind: Literal["owner", "event", "lead", "tool", "note"]
    text: str
    turn: int | None = None


class Say(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class SessionOut(SessionSummary):
    conversation: list[Said] = []
    runs: list[RunSummary] = []
    tokens_used: int = 0
    plan: PlanVersion | None = None  # the latest version


class ProjectOut(ProjectSummary):
    sessions: list[SessionSummary] = []
    runs: list[RunSummary] = []
    sources: list[Source] = []


class Event(BaseModel):
    seq: int
    ts: datetime
    source: Literal["agent", "run", "web"]  # web: the API's own log of atelier web calls
    track: str | None = None
    type: str
    message: str
    experiment_id: str | None = None
    status: str | None = None
    name: str | None = None
    value: float | None = None
    gpu_seconds: float | None = None


class DesktopOut(BaseModel):
    url: str


class GpuBox(BaseModel):
    """The GPU box as its owner sees it. `managed` is false for a fixed box at GPU_HOST, which
    the API neither starts nor stops; `problems` are doctor's from the last check."""

    managed: bool
    state: Literal["off", "starting", "ready", "stopping"]
    generation: int = 0
    ready_at: datetime | None = None
    busy_at: datetime | None = None
    idle_minutes: int
    keep_warm_until: datetime | None = None
    problems: list[str] = []
    error: str | None = None


class KeepWarm(BaseModel):
    hours: int = Field(ge=0, le=12)
