"""Projects, the sessions inside them, and the models a session can pick."""

from datetime import UTC, datetime
from uuid import uuid4

from dbos import DBOS, SetWorkflowID
from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import gate, gpubox, lead, picker, plans, reading
from app.config import get_settings
from app.db import get_engine
from app.llm import PlanProposal, direction_problems
from app.models import (
    BoardRow,
    DecisionRow,
    EventRow,
    InboxRow,
    LlmCallRow,
    MediaRow,
    PlanRow,
    ProjectRow,
    ReadRow,
    RequestRow,
    RunFileRow,
    RunRow,
    SessionRow,
    SourceRow,
    TrackRow,
    TurnRow,
    VmRow,
)
from app.routes import run_summary
from app.schemas import (
    Approve,
    ModelChoice,
    NewProject,
    NewSession,
    PlanVersion,
    ProjectOut,
    ProjectPatch,
    ProjectSummary,
    Say,
    SessionOut,
    SessionPatch,
    SessionSummary,
)
from app.workflows import run_project

router = APIRouter(prefix="/api")
IN_PROGRESS = ("starting", "running")


def _project(s: Session, project_id: str) -> ProjectRow:
    row = s.get(ProjectRow, project_id)
    if row is None:
        raise HTTPException(404, f"no project {project_id}")
    return row


def _session(s: Session, session_id: str) -> SessionRow:
    row = s.get(SessionRow, session_id)
    if row is None:
        raise HTTPException(404, f"no session {session_id}")
    return row


def open_session(s: Session, session_id: str) -> SessionRow:
    """The session, if it can still take a message or an approval."""
    row = _session(s, session_id)
    if row.archived_at or s.get(ProjectRow, row.project_id).archived_at:
        raise HTTPException(409, "the session or its project is archived")
    return row


def _project_summary(row: ProjectRow) -> ProjectSummary:
    return ProjectSummary(
        id=row.id, name=row.name, archived=row.archived_at is not None, created_at=row.created_at
    )


def _session_summary(row: SessionRow) -> SessionSummary:
    return SessionSummary(
        id=row.id,
        project_id=row.project_id,
        title=row.title,
        model=row.model,
        archived=row.archived_at is not None,
        created_at=row.created_at,
        working=row.working_turn is not None,
    )


def _runs(s: Session, **where) -> list:
    query = select(RunRow).filter_by(**where).order_by(RunRow.started_at)
    return [run_summary(r) for r in s.scalars(query)]


def _plan_version(row: PlanRow | None) -> PlanVersion | None:
    if row is None:
        return None
    return PlanVersion(
        version=row.version, author=row.author, status=row.status, run_id=row.run_id, plan=row.body
    )


def session_out(s: Session, row: SessionRow) -> SessionOut:
    return SessionOut(
        **_session_summary(row).model_dump(),
        conversation=lead.conversation(s, row.id),
        runs=_runs(s, session_id=row.id),
        tokens_used=lead.tokens_used(s, row.id),
        plan=_plan_version(plans.latest(s, row.id)),
    )


def _project_out(s: Session, row: ProjectRow) -> ProjectOut:
    sessions = s.scalars(
        select(SessionRow).where(SessionRow.project_id == row.id).order_by(SessionRow.created_at)
    )
    return ProjectOut(
        **_project_summary(row).model_dump(),
        sessions=[_session_summary(x) for x in sessions],
        runs=_runs(s, project_id=row.id),
        sources=reading.reading_list(s, row.id),
    )


def _archive(row, archived: bool | None) -> None:
    if archived is not None:
        row.archived_at = datetime.now(UTC) if archived else None


@router.get("/models")
def list_models() -> list[ModelChoice]:
    return [ModelChoice(id=c.id, provider=c.provider, name=c.name) for c in picker.choices()]


@router.post("/projects", status_code=201)
def create_project(body: NewProject) -> ProjectOut:
    with Session(get_engine()) as s:
        row = ProjectRow(id=uuid4().hex[:12], name=body.name.strip())
        s.add(row)
        s.commit()
        return _project_out(s, row)


@router.get("/projects")
def list_projects(archived: bool = False) -> list[ProjectSummary]:
    with Session(get_engine()) as s:
        flag = ProjectRow.archived_at.is_not(None) if archived else ProjectRow.archived_at.is_(None)
        rows = s.scalars(select(ProjectRow).where(flag).order_by(ProjectRow.created_at.desc()))
        return [_project_summary(r) for r in rows]


@router.get("/projects/{project_id}")
def get_project(project_id: str) -> ProjectOut:
    with Session(get_engine()) as s:
        return _project_out(s, _project(s, project_id))


@router.patch("/projects/{project_id}")
def update_project(project_id: str, body: ProjectPatch) -> ProjectOut:
    with Session(get_engine()) as s:
        row = _project(s, project_id)
        if body.name is not None:
            row.name = body.name.strip()
        _archive(row, body.archived)
        s.commit()
        return _project_out(s, row)


@router.post("/projects/{project_id}/sessions", status_code=201)
def create_session(project_id: str, body: NewSession) -> SessionOut:
    if body.model not in {c.id for c in picker.choices()}:
        raise HTTPException(422, f"{body.model} is not offered; GET /api/models lists what is")
    with Session(get_engine()) as s:
        if _project(s, project_id).archived_at:
            raise HTTPException(409, "the project is archived")
        row = SessionRow(
            id=uuid4().hex[:12], project_id=project_id, title=body.title.strip(), model=body.model
        )
        s.add(row)
        s.commit()
        return session_out(s, row)


@router.get("/sessions/{session_id}")
def get_session(session_id: str) -> SessionOut:
    with Session(get_engine()) as s:
        return session_out(s, _session(s, session_id))


@router.patch("/sessions/{session_id}")
def update_session(session_id: str, body: SessionPatch) -> SessionOut:
    with Session(get_engine()) as s:
        row = _session(s, session_id)
        if body.title is not None:
            row.title = body.title.strip()
        _archive(row, body.archived)
        s.commit()
        return session_out(s, row)


def _refuse_if_busy(s: Session, session_ids: list[str]) -> None:
    # Locks the sessions, so an approval that is starting a run waits for this delete to end or
    # is waited for: neither can slip a run in after the check.
    s.execute(select(SessionRow).where(SessionRow.id.in_(session_ids)).with_for_update())
    busy_run = s.scalar(
        select(func.count())
        .select_from(RunRow)
        .where(RunRow.session_id.in_(session_ids), RunRow.status.in_(IN_PROGRESS))
    )
    working = s.scalar(
        select(func.count())
        .select_from(SessionRow)
        .where(SessionRow.id.in_(session_ids), SessionRow.working_turn.is_not(None))
    )
    if busy_run or working:
        raise HTTPException(409, "a run or a turn of the lead is in progress; try when it ends")


def _delete_sessions(s: Session, session_ids: list[str]) -> None:
    """Children first: Postgres enforces the foreign keys that SQLite leaves unchecked."""
    runs = select(RunRow.id).where(RunRow.session_id.in_(session_ids))
    for table in (
        EventRow,
        LlmCallRow,
        MediaRow,
        RunFileRow,
        ReadRow,
        TrackRow,
        VmRow,
        DecisionRow,
        BoardRow,
        RequestRow,
    ):
        s.execute(delete(table).where(table.run_id.in_(runs)))
    s.execute(delete(ReadRow).where(ReadRow.session_id.in_(session_ids)))
    for table in (RunRow, PlanRow, TurnRow, InboxRow):
        s.execute(delete(table).where(table.session_id.in_(session_ids)))
    s.execute(delete(SessionRow).where(SessionRow.id.in_(session_ids)))


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: str) -> Response:
    with Session(get_engine()) as s:
        _session(s, session_id)
        _refuse_if_busy(s, [session_id])
        _delete_sessions(s, [session_id])
        s.commit()
    return Response(status_code=204)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str) -> Response:
    with Session(get_engine()) as s:
        _project(s, project_id)
        ids = list(s.scalars(select(SessionRow.id).where(SessionRow.project_id == project_id)))
        _refuse_if_busy(s, ids)
        _delete_sessions(s, ids)
        s.execute(delete(MediaRow).where(MediaRow.project_id == project_id))
        s.execute(delete(SourceRow).where(SourceRow.project_id == project_id))
        s.execute(delete(ProjectRow).where(ProjectRow.id == project_id))
        s.commit()
    return Response(status_code=204)


def add_event(s: Session, session_id: str, text: str) -> None:
    s.add(InboxRow(session_id=session_id, kind="event", text=text))


async def start_run_workflow(run_id: str) -> None:
    if not get_settings().dbos_enabled:
        return
    with SetWorkflowID(f"run-{run_id}"):
        await DBOS.start_workflow_async(run_project, run_id)


@router.post("/sessions/{session_id}/messages", status_code=202)
async def write(session_id: str, body: Say) -> SessionOut:
    """The owner's message to the lead. It opens a turn, or waits for the one running to end."""
    with Session(get_engine()) as s:
        open_session(s, session_id)
        s.add(InboxRow(session_id=session_id, kind="owner", text=body.text.strip()))
        s.commit()
    await lead.start(session_id)
    with Session(get_engine()) as s:
        return session_out(s, _session(s, session_id))


@router.put("/sessions/{session_id}/plan")
def edit_plan(session_id: str, body: PlanProposal) -> SessionOut:
    with Session(get_engine()) as s:
        row = open_session(s, session_id)
        try:
            plans.propose(s, session_id, body, "owner")
        except plans.PlanProblems as e:
            raise HTTPException(422, str(e)) from e
        s.commit()
        return session_out(s, row)


def _approvable(s: Session, session_id: str, version: int) -> PlanRow | None:
    """The plan to approve, or None when this version is already approved (a double click)."""
    row = plans.latest(s, session_id)
    if row is not None and row.version == version and row.status == "approved":
        return None
    if row is None or row.status != "proposed":
        raise HTTPException(409, "no plan waits for approval")
    if row.version != version:
        raise HTTPException(409, f"plan version {row.version} is the one waiting, not {version}")
    problems = gate.rule_problems(row.body) + direction_problems(row.body)
    if problems:
        raise HTTPException(409, "the plan cannot be approved: " + "; ".join(problems))
    running = s.scalar(
        select(func.count()).select_from(RunRow).where(RunRow.status.in_(IN_PROGRESS))
    )
    if running >= plans.MAX_CONCURRENT_RUNS:
        raise HTTPException(409, f"{running} runs are in progress; try again when one ends")
    mine = s.scalar(
        select(RunRow.id)
        .where(RunRow.session_id == session_id, RunRow.status.in_(IN_PROGRESS))
        .limit(1)
    )
    if mine:
        raise HTTPException(
            409, f"run {mine} of this session is in progress; approve the next plan when it ends"
        )
    return row


@router.post("/sessions/{session_id}/approve")
async def approve(session_id: str, body: Approve) -> SessionOut:
    run_id = None
    approved: dict = {}
    with Session(get_engine()) as s:
        # Held to the commit: a delete of the session waits, and a second approval of the same
        # moment waits and then finds the version approved.
        s.get(SessionRow, session_id, with_for_update=True)
        session = open_session(s, session_id)
        plan = _approvable(s, session_id, body.version)
        if plan is not None and plans.claim(s, plan.id):
            s.refresh(plan)
            at = datetime.now(UTC)
            plan.body = gate.freeze(plan.body, at)
            run_id = plans.start_run(s, session, plan.body, at)
            approved = plan.body
            plan.run_id = run_id
            add_event(
                s,
                session_id,
                f"The owner approved plan version {plan.version}. Run {run_id} is starting: "
                "open its VMs with open_vm and start its tracks with start_agent.",
            )
            s.commit()
        out = session_out(s, session)
    if run_id:
        await start_run_workflow(run_id)
        await gpubox.wake_for(approved)
        await lead.start(session_id)
    return out
