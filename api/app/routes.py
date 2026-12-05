import re
import secrets
from datetime import UTC, datetime
from uuid import uuid4

from dbos import DBOS, SetWorkflowID
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import fixtures, graph
from app.clients import boat
from app.config import get_settings
from app.db import get_engine
from app.models import EventRow, MediaRow, ProjectRow, RunRow
from app.schemas import (
    DesktopOut,
    Event,
    Graph,
    NewProject,
    Plan,
    Project,
    ProjectSummary,
    Run,
    RunExperiment,
)
from app.workflows import prepare_project, run_project

# Two runs share the one GPU box and the Boat account.
MAX_CONCURRENT_RUNS = 2

router = APIRouter(prefix="/api")


def _fixtures() -> bool:
    return get_settings().serve_fixtures


def _not_built() -> HTTPException:
    return HTTPException(501, "not built yet; run with SERVE_FIXTURES=true")


def _fixture(project_id: str) -> Project:
    if project_id not in fixtures.PROJECTS:
        raise HTTPException(404, f"no project {project_id}")
    return fixtures.PROJECTS[project_id]


def _row(s: Session, project_id: str) -> ProjectRow:
    row = s.get(ProjectRow, project_id)
    if row is None:
        raise HTTPException(404, f"no project {project_id}")
    return row


def _project_out(s: Session, row: ProjectRow) -> Project:
    st = get_settings()
    run = s.scalar(select(RunRow).where(RunRow.project_id == row.id))
    run_out = None
    if run is not None:
        last = run.last_event_at or run.started_at
        if last.tzinfo is None:  # SQLite drops the zone
            last = last.replace(tzinfo=UTC)
        run_out = Run(
            status=run.status,
            started_at=run.started_at,
            ended_at=run.ended_at,
            last_event_at=run.last_event_at,
            stalled=run.status == "running"
            and (datetime.now(UTC) - last).total_seconds() > st.stall_seconds,
            gpu_seconds=run.gpu_seconds,
            gpu_budget_seconds=run.gpu_budget_seconds,
            experiments=[RunExperiment.model_validate(x) for x in (run.experiments or [])],
        )
    return Project(
        id=row.id,
        question=row.question,
        status=row.status,
        created_at=row.created_at,
        failure=row.failure,
        sources=row.sources or [],
        plan=row.plan,
        run=run_out,
        findings=row.findings,
    )


async def start_prepare(project_id: str, question: str) -> None:
    if not get_settings().dbos_enabled:
        return
    with SetWorkflowID(f"prepare-{project_id}"):
        await DBOS.start_workflow_async(prepare_project, project_id, question)


@router.post("/projects", status_code=201)
async def create_project(body: NewProject) -> Project:
    if _fixtures():
        return fixtures.PROJECTS["fx-mapping"].model_copy(update={"question": body.question})
    pid = uuid4().hex[:12]
    with Session(get_engine()) as s:
        row = ProjectRow(id=pid, question=body.question.strip(), status="mapping", sources=[])
        s.add(row)
        s.commit()
        out = _project_out(s, row)
    await start_prepare(pid, out.question)
    return out


@router.get("/projects")
def list_projects() -> list[ProjectSummary]:
    if _fixtures():
        return [ProjectSummary.model_validate(p.model_dump()) for p in fixtures.PROJECTS.values()]
    with Session(get_engine()) as s:
        rows = s.scalars(select(ProjectRow).order_by(ProjectRow.created_at.desc()))
        return [ProjectSummary.model_validate(r, from_attributes=True) for r in rows]


@router.get(
    "/projects/{project_id}/media/{experiment_id}/{name}",
    response_class=Response,
    responses={200: {"content": {"video/mp4": {}}}, 206: {"content": {"video/mp4": {}}}},
)
def get_media(
    project_id: str, experiment_id: str, name: str, range: str | None = Header(None)
) -> Response:
    """A video the run rendered. Answers byte ranges, which browsers use to seek in <video>."""
    with Session(get_engine()) as s:
        data = s.scalar(
            select(MediaRow.content).where(
                MediaRow.project_id == project_id,
                MediaRow.experiment_id == experiment_id,
                MediaRow.name == name,
            )
        )
    if data is None:
        raise HTTPException(404, f"no video {experiment_id}/{name} in project {project_id}")
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", range or "")
    if not m or not (m[1] or m[2]):
        return Response(data, media_type="video/mp4", headers=headers)
    size = len(data)
    start = int(m[1]) if m[1] else max(0, size - int(m[2]))
    end = min(int(m[2]), size - 1) if m[1] and m[2] else size - 1
    if start >= size or start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return Response(data[start : end + 1], 206, media_type="video/mp4", headers=headers)


@router.get("/projects/{project_id}")
def get_project(project_id: str) -> Project:
    if _fixtures():
        return _fixture(project_id)
    with Session(get_engine()) as s:
        return _project_out(s, _row(s, project_id))


@router.post("/projects/{project_id}/approve")
async def approve_project(project_id: str) -> Project:
    if _fixtures():
        return _fixture(project_id).model_copy(
            update={"status": "running", "run": fixtures.RUN_RUNNING}
        )
    st = get_settings()
    with Session(get_engine()) as s:
        row = _row(s, project_id)
        if row.status in ("running", "done"):
            return _project_out(s, row)  # a second approve, e.g. a double click
        if row.status != "planned" or not row.plan:
            raise HTTPException(409, f"project is {row.status}, not planned")
        running = s.scalar(
            select(func.count())
            .select_from(RunRow)
            .where(RunRow.status.in_(("starting", "running")))
        )
        if running >= MAX_CONCURRENT_RUNS:
            raise HTTPException(409, f"{running} runs are in progress; try again when one ends")
        plan = Plan.model_validate(row.plan)
        run_id = uuid4().hex[:12]
        s.add(
            RunRow(
                id=run_id,
                project_id=row.id,
                status="starting",
                gpu_budget_seconds=plan.limits.gpu_budget_seconds,
                web_token=secrets.token_hex(24),
            )
        )
        row.status = "running"
        s.commit()
        out = _project_out(s, row)
    if st.dbos_enabled:
        with SetWorkflowID(f"run-{run_id}"):
            await DBOS.start_workflow_async(run_project, run_id)
    return out


@router.get("/projects/{project_id}/events")
def list_events(project_id: str, after: int = 0) -> list[Event]:
    if _fixtures():
        _fixture(project_id)
        return [e for e in fixtures.EVENTS if e.seq > after]
    with Session(get_engine()) as s:
        _row(s, project_id)
        rows = s.scalars(
            select(EventRow)
            .join(RunRow, RunRow.id == EventRow.run_id)
            .where(RunRow.project_id == project_id, EventRow.id > after)
            .order_by(EventRow.id)
            .limit(500)
        )
        out = []
        for r in rows:
            p = r.payload
            out.append(
                Event(
                    seq=r.id,
                    ts=r.ts,
                    source=r.source,
                    type=str(p.get("type", "")),
                    message=str(p.get("message") or p.get("text") or p.get("type", "")),
                    experiment_id=p.get("experiment_id"),
                    status=p.get("status"),
                    name=p.get("name"),
                    value=p.get("value") if isinstance(p.get("value"), int | float) else None,
                    gpu_seconds=p.get("gpu_seconds"),
                )
            )
        return out


@router.get("/projects/{project_id}/graph")
def get_graph(project_id: str) -> Graph:
    """The project as a graph: sources, hypotheses, the sandbox, experiments, GPU jobs and saved
    models, with a recorded-data summary for every training run and every sandbox."""
    if _fixtures():
        project = _fixture(project_id)
        events = [e.model_dump(mode="json") for e in fixtures.EVENTS] if project.run else []
        return graph.build(project, events, [])
    with Session(get_engine()) as s:
        project = _project_out(s, _row(s, project_id))
        run = s.scalar(select(RunRow).where(RunRow.project_id == project_id))
        if run is None:
            return graph.build(project, [], [])
        rows = s.scalars(select(EventRow).where(EventRow.run_id == run.id).order_by(EventRow.id))
        events = [{**r.payload, "ts": r.ts} for r in rows]
        found = graph.read_artifacts(get_settings().artifacts_dir, run.id)
        return graph.build(project, events, found, web_calls=run.web_calls)


@router.get("/projects/{project_id}/desktop")
async def get_desktop(project_id: str) -> DesktopOut:
    if _fixtures():
        _fixture(project_id)
        return DesktopOut(url="about:blank")
    with Session(get_engine()) as s:
        _row(s, project_id)
        run = s.scalar(select(RunRow).where(RunRow.project_id == project_id))
        sid = run.sandbox_id if run and run.status in ("starting", "running") else None
    url = await boat.desktop_url(sid) if sid else None
    if not url:
        raise HTTPException(404, "no live desktop for this project")
    return DesktopOut(url=url)
