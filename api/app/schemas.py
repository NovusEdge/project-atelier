"""The web contract. `openapi.json` is generated from these models."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ProjectStatus = Literal["mapping", "planning", "planned", "running", "done", "failed"]
RunStatus = Literal["starting", "running", "done", "failed"]
ExperimentStatus = Literal["pending", "running", "done", "failed"]
Verdict = Literal["supported", "refuted", "inconclusive"]


class Failure(BaseModel):
    stage: str
    service: str
    message: str


class Source(BaseModel):
    id: str  # "S1".."S8"; the report cites these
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


class Limits(BaseModel):
    """Shown with the plan, enforced by the harness."""

    gpu_budget_seconds: int
    cpu_job_seconds: int = 600
    jobs_per_experiment: int = 3
    identical_failures: int = 2
    agent_turns: int = 60
    wall_clock_seconds: int = 25 * 60
    no_progress_seconds: int = 8 * 60


class Plan(BaseModel):
    intent: str
    hypotheses: list[Hypothesis]
    experiments: list[PlannedExperiment]
    limits: Limits


class Metric(BaseModel):
    id: str | None = None  # "E1:exact_match"
    name: str
    value: float
    baseline: float | None = None
    job_id: str | None = None


class RunExperiment(BaseModel):
    id: str
    status: ExperimentStatus
    gpu_seconds: float = 0
    metrics: list[Metric] = []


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


class Findings(BaseModel):
    hypotheses: list[HypothesisVerdict]
    experiments: list[ExperimentResult]
    report_md: str
    next_directions: list[str]
    provenance: Provenance | None = None
    media: list[Media] = []


class ProjectSummary(BaseModel):
    id: str
    question: str
    status: ProjectStatus
    created_at: datetime


class Project(ProjectSummary):
    failure: Failure | None = None
    sources: list[Source] = []
    plan: Plan | None = None
    run: Run | None = None
    findings: Findings | None = None


class Event(BaseModel):
    seq: int
    ts: datetime
    source: Literal["agent", "run", "web"]  # web: the API's own log of ph web calls
    type: str
    message: str
    experiment_id: str | None = None
    status: str | None = None
    name: str | None = None
    value: float | None = None
    gpu_seconds: float | None = None


class NewProject(BaseModel):
    question: str = Field(min_length=10, max_length=500)


class DesktopOut(BaseModel):
    url: str


# --- Graph view: GET /api/projects/{id}/graph -------------------------------------------------

GraphNodeKind = Literal[
    "project", "source", "sandbox", "hypothesis", "experiment", "job", "artifact"
]
GraphEdgeKind = Literal["cites", "runs", "asks", "tested_by", "ran", "produced"]


class GraphNode(BaseModel):
    id: str  # "project", "S1", "sandbox:T1", "H1", "E1", "job:J1", "artifact:E1"
    kind: GraphNodeKind
    label: str
    status: str | None = None
    summary: str  # one line, built from recorded data only
    stats: dict[str, float | int | str | None] = {}


class GraphEdge(BaseModel):
    source: str
    target: str
    kind: GraphEdgeKind


class MetricSummary(BaseModel):
    experiment_id: str
    name: str
    value: float
    baseline: float | None = None
    delta_pct: float | None = None  # (value - baseline) / |baseline| * 100
    job_id: str | None = None


class TrainingSummary(BaseModel):
    """One GPU job: what it ran, how long, what it measured and wrote."""

    job_id: str
    experiment_id: str
    status: Literal["running", "done", "failed"]
    exit_code: int | None = None
    command: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    gpu_seconds: float = 0
    metrics: list[MetricSummary] = []
    output_files: int = 0
    output_bytes: int = 0
    summary: str


class Artifact(BaseModel):
    experiment_id: str
    size: int
    sha256: str
    path: str  # on the CPU host, under ARTIFACTS_DIR


class SandboxSummary(BaseModel):
    """One research sandbox (track): one Boat VM and its agent."""

    id: str  # "T1"
    status: RunStatus
    started_at: datetime
    ended_at: datetime | None = None
    duration_seconds: float
    gpu_seconds: float
    gpu_budget_seconds: int
    jobs_total: int
    jobs_done: int
    jobs_failed: int
    experiments_total: int
    experiments_done: int
    web_calls: int = 0
    verdicts: dict[str, int] = {}  # supported / refuted / inconclusive -> count
    best: list[MetricSummary] = []  # each experiment's metric with the largest change vs baseline
    artifacts: int = 0
    summary: str


class Graph(BaseModel):
    project_id: str
    question: str
    status: ProjectStatus
    generated_at: datetime
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    sandboxes: list[SandboxSummary]
    trainings: list[TrainingSummary]
