from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now() -> datetime:
    return datetime.now(UTC)


def aware(t: datetime | None) -> datetime | None:
    return t if t is None or t.tzinfo else t.replace(tzinfo=UTC)  # SQLite drops the zone


class ProjectRow(Base):
    """A named topic: its sessions, its runs and the reading list they share."""

    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SourceRow(Base):
    """One source on a project's reading list. Plans and reports cite the id, so an id is never
    reused or moved to another URL. Its text is in web_texts, which the web cache shares."""

    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("project_id", "url"),)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # "S1"
    url: Mapped[str] = mapped_column(String(2000))
    info: Mapped[dict] = mapped_column(JSON)  # schemas.Source
    text_sha256: Mapped[str] = mapped_column(ForeignKey("web_texts.sha256"))
    session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # who added it
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SessionRow(Base):
    """One conversation with the lead, on one model."""

    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    model: Mapped[str] = mapped_column(String(160))  # a picker id
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    # The turn now running. Set by a conditional update, so two turns never run at once.
    working_turn: Mapped[int | None] = mapped_column(Integer, nullable=True)
    web_calls: Mapped[int] = mapped_column(Integer, default=0)  # all, cached ones included
    paid_web_calls: Mapped[int] = mapped_column(Integer, default=0)  # those the cache missed


class InboxRow(Base):
    """What the lead has not read yet: the owner's messages and the runs' events. A turn takes
    every row of its session that no turn has taken, in order, as its prompt."""

    __tablename__ = "inbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # owner | event | board
    text: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    turn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class TurnRow(Base):
    """One turn of the lead. `messages` holds what the turn added to the conversation, in
    Pydantic AI's JSON; only done and capped turns become history."""

    __tablename__ = "turns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    status: Mapped[str] = mapped_column(String(8))  # working | done | capped | failed
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    messages: Mapped[list] = mapped_column(JSON, default=list)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class PlanRow(Base):
    """One version of a session's plan. An approved version is frozen and names its run."""

    __tablename__ = "plans"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[dict] = mapped_column(JSON)  # schemas.Plan
    author: Mapped[str] = mapped_column(String(8))  # lead | owner
    status: Mapped[str] = mapped_column(String(10))  # proposed | superseded | approved
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RunRow(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    question: Mapped[str] = mapped_column(Text)  # the approved plan's intent
    plan: Mapped[dict] = mapped_column(JSON)  # as approval froze it
    status: Mapped[str] = mapped_column(String(16))
    failure: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    findings: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Numbered run-wide, whichever track's file a line came from, so (run, source, seq) of events
    # stays unique with several tracks.
    agent_seq: Mapped[int] = mapped_column(Integer, default=0)
    events_seq: Mapped[int] = mapped_column(Integer, default=0)
    gpu_seconds: Mapped[float] = mapped_column(Float, default=0)
    gpu_budget_seconds: Mapped[int] = mapped_column(Integer)
    experiments: Mapped[list] = mapped_column(JSON, default=list)  # folded from events
    web_calls: Mapped[int] = mapped_column(Integer, default=0)  # all, cached ones included
    paid_web_calls: Mapped[int] = mapped_column(Integer, default=0)  # those the cache missed
    agent_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finish_reason: Mapped[str | None] = mapped_column(Text, nullable=True)  # the lead's finish_run


class EventRow(Base):
    __tablename__ = "events"
    __table_args__ = (UniqueConstraint("run_id", "source", "seq"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"))
    source: Mapped[str] = mapped_column(String(8))  # agent | run
    seq: Mapped[int] = mapped_column(Integer)
    track: Mapped[str | None] = mapped_column(String(4), nullable=True)  # None: the run's own
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSON)


class LlmCallRow(Base):
    """One model call a run's agent made through the gateway. A table of its own, because the
    API never alters a table and runs has no room for the counts."""

    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    track_id: Mapped[str | None] = mapped_column(String(4), nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    model: Mapped[str] = mapped_column(String(128))
    status: Mapped[int] = mapped_column(Integer)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)


class MediaRow(Base):
    """A video a run rendered, copied off its VM at settle; the VM is deleted afterwards."""

    __tablename__ = "media"
    id: Mapped[str] = mapped_column(String(300), primary_key=True)  # "<run>/<experiment>/<name>"
    project_id: Mapped[str] = mapped_column(String(32), index=True)
    run_id: Mapped[str] = mapped_column(String(32))
    experiment_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    job_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)


class RunFileRow(Base):
    """A file a settled track's job read, kept for the run's bundle: the workspace is deleted at
    teardown, and a bundle's evidence gate finds a job's settings only in these bytes, matched
    to the job by hash. Kept only while its sha256 is the one the job recorded."""

    __tablename__ = "run_files"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    track: Mapped[str] = mapped_column(String(4), primary_key=True)
    path: Mapped[str] = mapped_column(Text, primary_key=True)  # "exp/E1/config.json"
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class ReadRow(Base):
    """One section of a source the API served: to a run's agent, or to a session's lead. A run
    cannot write here, which is why the evidence gate takes this table over the workspace's own
    reading log. The gate counts only rows of its own run."""

    __tablename__ = "reads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"), index=True, nullable=True)
    track_id: Mapped[str | None] = mapped_column(String(4), nullable=True)
    session_id: Mapped[str | None] = mapped_column(
        ForeignKey("sessions.id"), index=True, nullable=True
    )
    source_id: Mapped[str] = mapped_column(String(16))
    section: Mapped[int] = mapped_column(Integer)
    chars: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class WebTextRow(Base):
    """A fetched page's text, stored once however many cache entries and sources point at it."""

    __tablename__ = "web_texts"
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    text: Mapped[str] = mapped_column(Text)


class WebCacheRow(Base):
    """One answer of the search provider, kept for the next call with the same key. A page is
    kept without its text, which `text_sha256` points at. No `expires_at`: kept for good."""

    __tablename__ = "web_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the call's key
    kind: Mapped[str] = mapped_column(String(8))  # search | page | extract
    reply: Mapped[dict | list] = mapped_column(JSON)
    text_sha256: Mapped[str | None] = mapped_column(ForeignKey("web_texts.sha256"), nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NetRunRow(Base):
    """A run record the registry has seen, in the state it reached."""

    __tablename__ = "net_runs"
    uri: Mapped[str] = mapped_column(String(600), primary_key=True)
    did: Mapped[str] = mapped_column(String(300), index=True)
    rkey: Mapped[str] = mapped_column(String(512))
    cid: Mapped[str] = mapped_column(String(100))
    # queued | refused | accepted | withdrawn
    state: Mapped[str] = mapped_column(String(16), index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(Boolean, default=False)
    # The reason of a refusal for good, kept while the row is queued again, so a second look at
    # the same version is refused without fetching a file. `reason` shows only the current state.
    refused_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    record: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # its row in /runs/index.json
    stub: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Text: the gate accepts a DID or a reference longer than any fixed column.
    node: Mapped[str | None] = mapped_column(Text, nullable=True)
    fork_of: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    reproduces: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    publisher_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set once the registry has fetched the record. The daily limit counts rows, so a row of a
    # fetched record is never deleted: deleting it would let a publisher reset the limit.
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NetAttestationRow(Base):
    __tablename__ = "net_attestations"
    uri: Mapped[str] = mapped_column(String(600), primary_key=True)
    node: Mapped[str] = mapped_column(String(300))
    cid: Mapped[str] = mapped_column(String(100))
    subject_uri: Mapped[str] = mapped_column(String(600), index=True)
    subject_cid: Mapped[str] = mapped_column(String(100))
    checks: Mapped[list] = mapped_column(JSON, default=list)
    harness_version: Mapped[str] = mapped_column(String(128))
    indexed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class NetBlockRow(Base):
    """An account the registry's operator blocked, and the reason its requests are refused."""

    __tablename__ = "net_blocks"
    did: Mapped[str] = mapped_column(String(300), primary_key=True)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PublicationRow(Base):
    """A run this node is publishing or has published."""

    __tablename__ = "node_publications"
    run_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    # The run record's createdAt, fixed at the licence step so that a retried publish writes the
    # same record with the same CID.
    record_created_at: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))  # draft | queued | written
    uri: Mapped[str | None] = mapped_column(String(600), nullable=True)
    cid: Mapped[str | None] = mapped_column(String(100), nullable=True)
    attestation_uri: Mapped[str | None] = mapped_column(String(600), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class GpuBoxRow(Base):
    """The GPU box the API creates and deletes: one row, id "box". A fixed box at GPU_HOST has
    none. `busy_at` is the idle clock; `generation` names the instance atelier-gpu-<n>."""

    __tablename__ = "gpu_box"
    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    generation: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(10), default="off")  # off|starting|ready|stopping
    host: Mapped[str | None] = mapped_column(String(64), nullable=True)
    host_key: Mapped[str | None] = mapped_column(Text, nullable=True)  # "ssh-ed25519 AAAA..."
    busy_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    keep_warm_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    misses: Mapped[int] = mapped_column(Integer, default=0)  # probes in a row with no answer
    doctor: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Runs that asked for this box and have not finished copying their outputs from it.
    run_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VmRow(Base):
    """A sandbox VM of a run's plan. Approval writes it as planned; the lead's open_vm and close_vm
    move it, and the run's workflow creates and deletes the sandbox."""

    __tablename__ = "vms"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(4), primary_key=True)  # "V1"
    size: Mapped[str] = mapped_column(String(8))  # small | default | large
    reason: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(8), default="planned")
    sandbox_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TrackRow(Base):
    """One track of a run: an agent in a workspace container on one of the run's VMs. `plan` is
    the slice of the run's plan it carries out, and its gate checks it against that slice."""

    __tablename__ = "tracks"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(4), primary_key=True)  # "T1"
    title: Mapped[str] = mapped_column(String(120))
    vm: Mapped[str] = mapped_column(String(4))
    cpus: Mapped[float] = mapped_column(Float)
    memory_gb: Mapped[int] = mapped_column(Integer)
    gpu_shares: Mapped[int] = mapped_column(Integer)  # the most its jobs hold at once
    harness: Mapped[str] = mapped_column(String(8))
    model: Mapped[str] = mapped_column(String(160))
    plan: Mapped[dict] = mapped_column(JSON)
    # The workspace's credential for the API: the model gateway, atelier web, read and gpu take
    # it, and only while the track runs.
    token: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(8), default="planned")
    outcome: Mapped[str | None] = mapped_column(String(8), nullable=True)  # done|failed|stopped
    failure: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    findings: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # schemas.Findings
    # The track's jobs.jsonl records, read when it settles whatever became of its results: a track
    # stopped at a cap has no findings, and the collector still copies its finished experiments.
    jobs: Mapped[list] = mapped_column(JSON, default=list)
    agent_offset: Mapped[int] = mapped_column(Integer, default=0)
    events_offset: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DecisionRow(Base):
    """A change the lead made to a run's compute or tracks, with the reason it gave."""

    __tablename__ = "decisions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    tool: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(JSON)


class BoardRow(Base):
    """A post on a run's board. `track` is its author, None for the lead; `to` is the one track
    it is for, or "lead", or None for everyone. A dataset post names its dataset; a proposal
    keeps the lead's answer (accepted | merged | jobs | rejected)."""

    __tablename__ = "board"
    # A dataset's name is its folder on the box, so two posts of one name would hand over one
    # folder as two datasets. Other posts have no name, and NULLs never collide.
    __table_args__ = (UniqueConstraint("run_id", "name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    track: Mapped[str | None] = mapped_column(String(4), nullable=True)
    kind: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    to: Mapped[str | None] = mapped_column(String(4), nullable=True)
    name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    answer: Mapped[str | None] = mapped_column(String(8), nullable=True)


class RequestRow(Base):
    """Something beyond the approved plan or the run's limits, waiting for the owner: a new
    track, GPU shares past the plan's total, or more GPU seconds, model tokens or web calls.
    `detail` holds what an approval carries out."""

    __tablename__ = "requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    kind: Mapped[str] = mapped_column(String(12))
    detail: Mapped[dict] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(8), default="waiting")
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
